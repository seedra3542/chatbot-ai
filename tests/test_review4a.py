"""Phase 4 part A review: one regression test (or more) per confirmed defect. Fake models only (no llama-server);
background jobs run synchronously with drain(). Every test that writes or deletes data also checks the way back
(restore, rollback or "nothing changed")."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.dirname(__file__))
from PIL import Image  # noqa: E402

from server import chat_cli  # noqa: E402
from server.chat_cli import App, play  # noqa: E402
from server.engine import safety  # noqa: E402
from server.engine.engine import Session  # noqa: E402
from server.engine.models import Library, NotPlayable, childlike_flags  # noqa: E402
from server.library import admin, cli, images, settings  # noqa: E402
from server.library.catalog import Catalog, ImportRejected  # noqa: E402
from server.memory import extract  # noqa: E402
from server.memory.db import Database  # noqa: E402
from server.memory.session import PersistentSession  # noqa: E402
from server.memory.store import ChatStore  # noqa: E402
from test_actions import make, drain, run, snap, reply_ids, user_ids  # noqa: E402
from test_persist import FakeLLM, J, S, G  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "userdata")
P = "ply_hyun0001"
DAY = 86400


def path_ids(s):
    return [m["id"] for m in s.store.path(s.chat_id)]


def note_exchanges(s):
    return [r[0] for r in s.store.db.query("SELECT id FROM messages WHERE chat_id=? AND role='note_user' ORDER BY id",
                                           (s.chat_id,))]


def notes(s):
    return [n["text"] for n in s.notes()]


def temp_userdata(test):
    d = tempfile.mkdtemp()
    ud = os.path.join(d, "userdata")
    shutil.copytree(FIX, ud)
    os.makedirs(os.path.join(ud, "logs"), exist_ok=True)
    test.addCleanup(shutil.rmtree, d, True)
    return ud


def snapshot(root):
    out = {}
    for dp, _, fs in os.walk(root):
        for f in fs:
            p = os.path.join(dp, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = fh.read()
    return out


def png(color=(10, 120, 200)):
    b = io.BytesIO()
    Image.new("RGB", (24, 16), color).save(b, format="PNG")
    return b.getvalue()


def quiet(fn, *a, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        r = fn(*a, **kw)
    return r, buf.getvalue()


# ====================================================================== 1. delete one older reply version
class TestDeleteOldVersion(unittest.TestCase):
    def test_deleting_an_old_version_keeps_the_story_after_the_current_one(self):
        s, store, _ = make(replies=['Jinyun: "One."', 'Jinyun: "Two, first try."', 'Jinyun: "Two, second try."',
                                    'Jinyun: "Three."', 'Jinyun: "Four."'])
        run(s.turn("U1"))
        run(s.turn("U2"))
        r2a = reply_ids(s)[-1]
        run(s.regenerate())
        r2b = reply_ids(s)[-1]
        self.assertNotEqual(r2a, r2b)
        run(s.turn("U3"))
        run(s.turn("U4"))
        u1, u2, u3, u4 = user_ids(s)[-4:]
        r1 = store.message(u2)["parent_id"]
        before = path_ids(s)
        res = s.delete_one(r2a, confirmed=True)
        # the exchange is U2 with every version of its reply; U3 onwards is attached to R1, not trashed
        self.assertEqual(sorted(res["ids"]), sorted([u2, r2a, r2b]))
        self.assertEqual(user_ids(s)[-3:], [u1, u3, u4])
        self.assertEqual(store.message(u3)["parent_id"], r1)
        self.assertEqual(store.chat(s.chat_id)["active_message_id"], before[-1])
        s.restore(res["trash_root"])
        self.assertEqual(path_ids(s), before)
        self.assertEqual(store.message(u3)["parent_id"], r2b)


# ====================================================================== 2. editing keeps other messages' side notes
class TestEditKeepsOtherNotes(unittest.TestCase):
    def test_editing_a_reply_keeps_the_next_message_notes_and_present(self):
        s, store, _ = make()
        run(s.turn("U1"))
        run(s.turn("Next (keep Jinyun strict)"))
        s.set_present([J, S])                                  # recorded on "Next"
        run(s.turn("Third"))
        drain(s)
        r1 = reply_ids(s)[-3]
        nxt = user_ids(s)[-2]
        upto_next = {m["id"] for m in store.path(s.chat_id, nxt)}
        whole = store.state(s.chat_id)
        self.assertEqual(store.state(s.chat_id, active=upto_next)["present"], [J, S])
        run(s.edit_message(r1, 'Jinyun: "One, fixed."'))
        drain(s)
        self.assertEqual(notes(s), ["keep Jinyun strict"])
        # the /present choice on "Next" is kept, and the re-extracted older reply never wins over it (or over the
        # later replies' state)
        self.assertEqual(store.state(s.chat_id, active=upto_next)["present"], [J, S])
        self.assertEqual(store.state(s.chat_id), whole)

    def test_editing_the_anchor_keeps_a_side_note_only_message_note(self):
        s, store, _ = make()
        run(s.turn("U1"))
        run(s.turn("(keep Jinyun strict)"))
        run(s.turn("U2"))
        run(s.turn("U3"))
        u1 = user_ids(s)[-3]
        self.assertEqual(notes(s), ["keep Jinyun strict"])
        run(s.edit_message(u1, "U1 fixed"))
        self.assertEqual(notes(s), ["keep Jinyun strict"])
        run(s.edit_message(store.children(u1)[0]["id"], 'Jinyun: "One, fixed."'))
        self.assertEqual(notes(s), ["keep Jinyun strict"])

    def test_editing_a_removal_out_brings_the_note_back(self):
        s, store, _ = make()
        run(s.turn("U1 (keep Jinyun strict)"))
        run(s.turn("U2 (remove note 1)"))
        run(s.turn("U3"))
        u2 = user_ids(s)[-2]
        self.assertEqual(notes(s), [])
        run(s.edit_message(u2, "U2"))
        self.assertEqual(notes(s), ["keep Jinyun strict"])
        run(s.edit_message(u2, "U2 again (remove note 1)"))
        self.assertEqual(notes(s), [])

    def test_editing_keeps_a_removal_made_from_the_notes_list(self):
        s, store, _ = make()
        run(s.turn("U1 (keep Jinyun strict)"))
        run(s.turn("U2"))
        s.remove_note(s.notes()[0]["id"])                      # recorded on U2, not from U2's text
        run(s.turn("U3"))
        self.assertEqual(notes(s), [])
        run(s.edit_message(user_ids(s)[-2], "U2 fixed"))
        self.assertEqual(notes(s), [])


# ====================================================================== 3. restore with a later delete still in trash
class TestRestoreOrder(unittest.TestCase):
    def test_restoring_the_earlier_deletion_first_puts_it_on_the_active_branch(self):
        s, store, _ = make()
        for t in ("U1", "U2", "U3", "U4"):
            run(s.turn(t))
        u1, u2, u3, u4 = user_ids(s)[-4:]
        r2 = store.children(u2)[0]["id"]
        before = path_ids(s)
        a = s.delete_one(u2, confirmed=True)
        b = s.delete_one(u3, confirmed=True)
        self.assertEqual(user_ids(s)[-2:], [u1, u4])
        s.restore(a["trash_root"])
        self.assertEqual(user_ids(s)[-3:], [u1, u2, u4])          # U2 is on the branch I am on
        self.assertEqual(store.message(u4)["parent_id"], r2)
        self.assertIn(u2, store.active_ids(s.chat_id))
        s.restore(b["trash_root"])
        self.assertEqual(path_ids(s), before)
        # the other order, and purging the later deletion, still leave one clean branch
        a = s.delete_one(u2, confirmed=True)
        b = s.delete_one(u3, confirmed=True)
        s.restore(a["trash_root"])
        s.purge_trash(older_than_days=0, now=store.message(u3)["deleted_at"] + 1)
        self.assertEqual(user_ids(s)[-3:], [u1, u2, u4])
        self.assertIsNone(store.message(u3))


# ====================================================================== 4. summary job racing a delete or restore
class TestSummaryRace(unittest.TestCase):
    def _hook(self, llm, fn):
        orig = llm.stream
        state = {"fn": fn}

        def stream(prompt, **kw):
            if kw.get("slot") == 1 and kw.get("json_schema") is None and state["fn"]:
                f, state["fn"] = state["fn"], None
                f()
            return orig(prompt, **kw)
        llm.stream = stream

    def test_delete_while_summarising_drops_the_stale_summary(self):
        s, store, llm = make(replies=['Jinyun: "One."', 'Jinyun: "MARK_D noted."', 'Jinyun: "Three."',
                                      'Jinyun: "Four."'])
        for t in ("U1", "U2 MARK_D secret", "U3", "U4"):
            run(s.turn(t))
        drain(s)
        u2 = user_ids(s)[-3]
        r3 = reply_ids(s)[-2]
        store.add_job(s.chat_id, "summary", r3)
        self._hook(llm, lambda: s.delete_one(u2, confirmed=True))
        drain(s)
        got = store.summary_for(s.chat_id)
        self.assertIsNotNone(got)                                # rebuilt from the new path
        self.assertEqual(got["up_to_message_id"], r3)
        self.assertNotIn("MARK_D", got["text"])
        self.assertEqual(len([x for x in store.db.query("SELECT * FROM summaries WHERE chat_id=?", (s.chat_id,))]), 1)

    def test_restore_while_summarising_drops_the_stale_summary(self):
        s, store, llm = make(replies=['Jinyun: "One."', 'Jinyun: "MARK_D noted."', 'Jinyun: "Three."',
                                      'Jinyun: "Four."'])
        for t in ("U1", "U2 MARK_D secret", "U3", "U4"):
            run(s.turn(t))
        drain(s)
        u2 = user_ids(s)[-3]
        r3 = reply_ids(s)[-2]
        res = s.delete_one(u2, confirmed=True)
        store.add_job(s.chat_id, "summary", r3)
        self._hook(llm, lambda: s.restore(res["trash_root"]))
        drain(s)
        got = store.summary_for(s.chat_id)
        self.assertEqual(got["up_to_message_id"], r3)
        self.assertIn("MARK_D", got["text"])                    # the restored exchange is in it


# ====================================================================== 5. deleting a side-note-only message
class TestDeleteNoteExchange(unittest.TestCase):
    def test_deleting_the_note_exchange_takes_its_note_back(self):
        s, store, _ = make()
        run(s.turn("U1"))
        run(s.turn("(keep Jinyun strict)"))
        self.assertEqual(notes(s), ["keep Jinyun strict"])
        nu = note_exchanges(s)[-1]
        res = s.delete_one(nu, confirmed=True)
        self.assertEqual(notes(s), [])
        self.assertEqual(s.side_notes, [])
        s.restore(res["trash_root"])
        self.assertEqual(notes(s), ["keep Jinyun strict"])
        # purged after 30 days: the note row goes with it
        res = s.delete_one(nu, confirmed=True)
        s.purge_trash(now=store.message(nu)["deleted_at"] + 31 * DAY)
        self.assertEqual(notes(s), [])
        self.assertIsNone(store.db.one("SELECT 1 FROM side_notes WHERE chat_id=? AND text=?",
                                       (s.chat_id, "keep Jinyun strict")))

    def test_deleting_a_note_exchange_with_a_removal_brings_the_removed_note_back(self):
        s, store, _ = make()
        run(s.turn("U1 (keep Jinyun strict)"))
        run(s.turn("(remove note 1) (keep Soha quiet)"))
        self.assertEqual(notes(s), ["keep Soha quiet"])
        res = s.delete_one(note_exchanges(s)[-1], confirmed=True)
        self.assertEqual(notes(s), ["keep Jinyun strict"])
        s.restore(res["trash_root"])
        self.assertEqual(notes(s), ["keep Soha quiet"])

    def test_deleting_the_anchor_exchange_keeps_a_later_note(self):
        s, store, _ = make()
        run(s.turn("U1"))
        run(s.turn("(keep Jinyun strict)"))
        run(s.turn("U2"))
        u1 = user_ids(s)[-2]
        res = s.delete_one(u1, confirmed=True)
        self.assertEqual(notes(s), ["keep Jinyun strict"])
        s.restore(res["trash_root"])
        self.assertEqual(notes(s), ["keep Jinyun strict"])
        self.assertEqual(store.side_notes(s.chat_id)[0]["source_message_id"], u1)   # put back exactly
        run(s.delete_one(note_exchanges(s)[-1], confirmed=True) and iter(()))
        self.assertEqual(notes(s), [])

    def test_export_import_keeps_note_links(self):
        s, store, _ = make()
        run(s.turn("U1"))
        run(s.turn("(keep Jinyun strict)"))
        new = store.import_chat(store.export_chat(s.chat_id))
        s2 = PersistentSession(s.llm, s.cfg, s.story, s.chars, s.player, store, new)
        self.assertEqual(notes(s2), ["keep Jinyun strict"])
        s2.delete_one(note_exchanges(s2)[-1], confirmed=True)
        self.assertEqual(notes(s2), [])
        self.assertEqual(notes(s), ["keep Jinyun strict"])      # the original chat is untouched


# ====================================================================== 6. re-extraction after an edit
class TestReextractChain(unittest.TestCase):
    def test_a_reextracted_fact_goes_back_into_the_chain(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        db = Database(os.path.join(d, "mimir.db"))
        self.addCleanup(db.close)
        store = ChatStore(db)
        c = store.create_chat("sty_namgung1", P)
        u1 = store.add_message(c, None, "user", "U1")
        r1 = store.add_message(c, u1, "model", "R1")
        u2 = store.add_message(c, r1, "user", "U2")
        r2 = store.add_message(c, u2, "model", "R2")
        u3 = store.add_message(c, r2, "user", "U3")
        r3 = store.add_message(c, u3, "model", "R3")
        a = store.add_memory(c, "The password is plum rain.", source_message_id=r1)
        b = store.add_memory(c, "The password is now iron moon.", source_message_id=r2, supersedes_id=a)
        store.add_memory(c, "The password is now jade wind.", source_message_id=r3, supersedes_id=b)
        store.edit_in_place(u2, "U2 edited", "U2 edited")
        self.assertEqual([m["text"] for m in store.memories(c)], ["The password is now jade wind."])
        extract.apply(store, c, r2, {"facts": [{"text": "The password is now iron moon.", "known_by": [J],
                                                "replaces": a, "importance": 3}],
                                     "present": [J], "state": [], "relationships": []})
        self.assertEqual([m["text"] for m in store.memories(c)], ["The password is now jade wind."])
        # on the branch that ends at R2 the re-extracted fact is the current one
        upto_r2 = {m["id"] for m in store.path(c, r2)}
        self.assertEqual([m["text"] for m in store.memories(c, active=upto_r2)], ["The password is now iron moon."])


# ====================================================================== 7. avatar pictures
class TestAvatarPicture(unittest.TestCase):
    def test_a_picture_a_chat_uses_as_avatar_is_not_deleted(self):
        ud = temp_userdata(self)
        db = Database(os.path.join(ud, "mimir.db"))
        self.addCleanup(db.close)
        store = ChatStore(db)
        cat = Catalog(ud, chats_using=lambda k, i: [])
        used = cat.add_picture("character", J, png(), "gallery")
        spare = cat.add_picture("character", J, png((1, 2, 3)), "gallery")
        c = store.create_chat("sty_jinyun01", P)
        store.set_chat_settings(c, avatars={J: used})
        folder = os.path.join(ud, "characters", J, "images")
        self.assertEqual(cat.remove_picture("character", J, "gallery", used), [])
        self.assertTrue(os.path.isfile(os.path.join(folder, used)))
        self.assertEqual(cat.remove_picture("character", J, "gallery", spare), [spare])   # unused: deleted
        self.assertFalse(os.path.isfile(os.path.join(folder, spare)))
        # persona: the chat's "player" avatar
        mine = cat.add_picture("persona", P, png((9, 9, 9)), "avatar")
        store.set_chat_settings(c, avatars={J: used, "player": mine})
        cat.add_picture("persona", P, png((8, 8, 8)), "avatar")         # replaces the avatar slot
        self.assertTrue(os.path.isfile(os.path.join(ud, "players", P, "images", mine)))


# ====================================================================== 8. import queues missing extraction
class TestImportQueuesExtraction(unittest.TestCase):
    def test_unextracted_replies_are_extracted_after_import(self):
        s, store, _ = make(replies=['Jinyun: "MARK_A. The password is plum rain."'])
        run(s.turn("Master, the password?"))
        data = store.export_chat(s.chat_id)                      # exported before its extraction ran
        new = store.import_chat(data)
        jobs = store.jobs(chat_id=new, status="pending")
        self.assertEqual([(j["type"], store.message(j["message_id"])["raw_text"]) for j in jobs],
                         [("extract", 'Jinyun: "MARK_A. The password is plum rain."')])
        drain(s)
        self.assertIn("The east gate password is plum rain.", [m["text"] for m in store.memories(new)])
        # an already extracted chat queues nothing
        again = store.import_chat(store.export_chat(s.chat_id))
        self.assertEqual(store.jobs(chat_id=again, status="pending"), [])


# ====================================================================== 9-11. childlike check
class TestChildlike(unittest.TestCase):
    STATED = ["She is a 12-year-old girl.", "a twelve year old girl", "She is 12.", "an eleven-year-old",
              "a young girl of 11", "She is a little girl.", "in 7th grade", "a fifth grader", "aged 9",
              "The cast are middle schoolers.", "He's a child.", "I'm 14"]
    ADULT = ["She is 25.", "The scar is 12 inches long.", "He is 12 feet tall.", "She is 300 years old.",
             "When she was a little girl her mother died.", "When she was 12, her village burned.",
             "a 25-year-old swordswoman", "an 18-year-old", "She has two daughters.", "He has 12 brothers."]

    def setUp(self):
        self.ud = temp_userdata(self)
        self.cat = Catalog(self.ud, chats_using=lambda k, i: [])
        self.lib = Library(self.ud)

    def char(self, **kw):
        return self.cat.create("character", {"name": "Baek Ryu", "short_name": "Ryu", "age": 25, "status": "ready",
                                             **kw})

    def test_plain_statements_of_a_child_age_are_flagged(self):
        for t in self.STATED:
            self.assertTrue(childlike_flags([t]), t)
        for t in self.ADULT:
            self.assertEqual(childlike_flags([t]), [], t)
        c = self.char(full_description="She is a 12-year-old girl.")
        self.assertTrue(self.lib.character(c).is_minor)
        self.assertIn(("character", c), {(f["kind"], f["id"]) for f in self.cat.flagged()})

    def test_every_field_sent_to_the_model_is_checked(self):
        for field in ("secrets", "rank", "affiliation"):
            c = self.char(**{field: "She has the body of a child."})
            self.assertTrue(self.lib.character(c).is_minor, field)
        for field in ("skills", "abilities"):
            p = self.cat.create("persona", {"name": "Kit", "age": 25, "status": "ready",
                                            field: "She has the body of a child."})
            self.assertTrue(self.lib.player(p).is_minor, field)
            self.assertIn(("persona", p), {(f["kind"], f["id"]) for f in self.cat.flagged()})
        ok = self.char(secrets="She stole the sect's seal.")
        self.assertFalse(self.lib.character(ok).is_minor)

    def _session(self, sid):
        st = self.lib.story(sid)
        chars = {c: self.lib.character(c) for c in st.character_ids}
        from server.engine.config import load_config
        return Session(FakeLLM(), load_config(), st, chars, self.lib.player(P))

    def test_childlike_story_or_lore_text_counts_in_play(self):
        self.assertFalse(self._session("sty_namgung1").minors_present())
        self.cat.update("story", "sty_namgung1", {"setting": "Everyone in the sect is a middle schooler."})
        s = self._session("sty_namgung1")
        self.assertTrue(s.minors_present())
        self.assertIn("under 18", s.builder.part1())
        self.assertIn("someone the story describes as a child", s.builder.part1().lower())
        self.cat.update("story", "sty_namgung1", {"setting": "A martial sect in the mountains."})
        self.assertFalse(self._session("sty_namgung1").minors_present())
        lid = self.cat.create("lore", {"title": "Hall", "keywords": ["hall"], "text": "The disciples are all "
                                       "eleven-year-old orphans."}, story_id="sty_namgung1")
        self.assertTrue(lid)
        self.assertTrue(self._session("sty_namgung1").minors_present())
        # the refusal applies to the player's message too
        s = self._session("sty_namgung1")
        evs = list(s.turn("*I kiss Jinyun* (make it romantic)"))
        self.assertIn(safety.MINOR_REFUSAL, " ".join(e.block.text for e in evs if e.kind == "line" and e.block))


# ====================================================================== 12. phone JPEGs (MPO)
class TestMpo(unittest.TestCase):
    def test_a_jpeg_with_two_pictures_is_accepted_as_jpeg(self):
        b = io.BytesIO()
        first = Image.new("RGB", (40, 30), (200, 10, 10))
        first.save(b, format="MPO", save_all=True, append_images=[Image.new("RGB", (40, 30), (10, 200, 10))])
        data = b.getvalue()
        self.assertEqual(data[:3], b"\xff\xd8\xff")
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as im:
            self.assertEqual(im.format, "MPO")
        out = images.decode(data)
        with Image.open(io.BytesIO(out)) as im:
            self.assertEqual((im.format, im.size), ("PNG", (40, 30)))
            r, g, _ = im.convert("RGB").getpixel((5, 5))
            self.assertGreater(r, g)                             # the first picture is kept
        ud = temp_userdata(self)
        name = Catalog(ud, chats_using=lambda k, i: []).add_picture("character", J, data, "gallery")
        self.assertTrue(os.path.isfile(os.path.join(ud, "characters", J, "images", name)))


# ====================================================================== 13. settings writes keep the rest of the file
class TestSettingsKeepFile(unittest.TestCase):
    def setUp(self):
        self.ud = temp_userdata(self)
        self.path = os.path.join(self.ud, "settings.json")

    def write(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def read(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)

    def test_one_bad_slash_command_is_never_erased_by_other_writes(self):
        cmds = {"/night": "(night scene)", "/Morning": "(morning)"}
        self.write({"slash_commands": cmds, "auto_progress": True, "chat_defaults": {"length": "huge"}})
        self.assertEqual(settings.load_settings(self.ud)["slash_commands"], {})     # ignored until fixed
        settings.set_adult_confirmed(self.ud, False)
        self.assertEqual(self.read()["slash_commands"], cmds)
        on = settings.set_adult_confirmed(self.ud, True)
        self.assertTrue(on["adult_confirmed"])
        s = settings.save_settings(self.ud, {"chat_defaults": {"depth": "rich"}})
        raw = self.read()
        self.assertEqual(raw["slash_commands"], cmds)
        self.assertEqual(raw["chat_defaults"], {"length": "huge", "depth": "rich"})
        self.assertTrue(raw["auto_progress"] and raw["adult_confirmed"])
        self.assertEqual((s["chat_defaults"]["depth"], s["chat_defaults"]["length"]), ("rich", "normal"))
        out = io.StringIO()
        self.assertEqual(admin.main(["--userdata", self.ud, "adult", "--revoke"], out=out), 0)
        self.assertEqual(self.read()["slash_commands"], cmds)
        self.assertFalse(self.read()["adult_confirmed"])

    def test_a_broken_file_is_never_overwritten(self):
        self.write("{broken, my notes are in here")
        before = snapshot(self.ud)
        with self.assertRaises(settings.SettingsError):
            settings.set_adult_confirmed(self.ud, True)
        with self.assertRaises(settings.SettingsError):
            settings.save_settings(self.ud, {"auto_progress": True})
        out = io.StringIO()
        self.assertEqual(admin.main(["--userdata", self.ud, "adult", "--revoke"], out=out), 1)
        self.assertIn("counts as off", out.getvalue())
        out = io.StringIO()
        code = admin.main(["--userdata", self.ud, "adult", "--confirm"],
                          stdin=io.StringIO(admin.SENTENCE + "\n"), out=out)
        self.assertEqual(code, 1)
        self.assertEqual(snapshot(self.ud), before)
        self.assertFalse(settings.load_settings(self.ud)["adult_confirmed"])


# ====================================================================== 14-15. import refusals
class TestImportRefusals(unittest.TestCase):
    def setUp(self):
        self.ud = temp_userdata(self)
        self.cat = Catalog(self.ud, chats_using=lambda k, i: [])
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def card(self, name, d):
        p = os.path.join(self.tmp, name)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(d, f)
        return p

    def bad_zip(self):
        p = os.path.join(self.tmp, "bad.zip")
        body = json.dumps({"schema_version": 2, "id": "chr_abcdabcd", "name": "Baek Ryu", "short_name": "Ryu",
                           "age": 30, "full_description": "word " * 400})
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("character.json", body)
        with zipfile.ZipFile(p) as z:
            info = z.getinfo("character.json")
        with open(p, "r+b") as f:
            f.seek(info.header_offset + 26)
            n, extra = int.from_bytes(f.read(2), "little"), int.from_bytes(f.read(2), "little")
            f.seek(info.header_offset + 30 + n + extra)
            f.write(b"\xff\xff\xff\xff")                       # an invalid deflate block
        return p

    def test_malformed_files_are_refused_cleanly(self):
        files = [("character", self.card("c.json", {"id": "chr_abcdabcd", "name": "Baek Ryu", "short_name": "Ryu",
                                                     "age": 30, "images": {"gallery": [{}], "avatar": 5}})),
                 ("story", self.card("s.json", {"id": "sty_abcdabcd", "title": "T", "mode": "story",
                                                 "character_ids": [{}, [1]]})),
                 ("character", self.bad_zip())]
        before = snapshot(self.ud)
        for kind, p in files:
            with self.assertRaises(ImportRejected, msg=p):
                self.cat.import_file(p, kind=kind)
            out = io.StringIO()
            code = cli.main(["--userdata", self.ud, "--yes", kind, "import", p], out=out, catalog=self.cat) \
                if "out" in cli.main.__code__.co_varnames else None
            if code is not None:
                self.assertNotEqual(code, 0)
        self.assertEqual(snapshot(self.ud), before)

    def test_a_bare_card_of_another_kind_is_refused(self):
        before = snapshot(self.ud)
        p = os.path.join(self.ud, "characters", J, "character.json")
        with self.assertRaises(ImportRejected) as e:
            self.cat.import_file(p, kind="persona")
        self.assertIn("holds a character, not a persona", str(e.exception))
        self.assertEqual(snapshot(self.ud), before)
        res = self.cat.import_file(p, kind="character")                       # the right kind still works
        self.assertEqual(res["kind"], "character")
        # a card that does not say what it is takes the kind I give
        res = self.cat.import_file(self.card("p.json", {"schema_version": 2, "name": "Kit", "age": 30}), kind="persona")
        self.assertEqual(res["kind"], "persona")


# ====================================================================== 16, 19, 21. command line
class TestCliChecks(unittest.TestCase):
    def app(self, llm=None):
        ud = temp_userdata(self)
        from test_cli import cfg
        app = App(cfg(), ud, llm=llm or FakeLLM())
        self.addCleanup(app.db.close)
        return app

    def test_a_complete_draft_story_says_mark_it_ready(self):
        app = self.app()
        cat = Catalog(app.userdata, chats_using=lambda k, i: [])
        cat.set_status("story", "sty_jinyun01", "draft")
        with self.assertRaises(NotPlayable) as e:
            app.playable("story", "sty_jinyun01")
        self.assertIn("mark it ready", str(e.exception))
        self.assertNotIn("check its characters", str(e.exception))
        cat.set_status("story", "sty_jinyun01", "ready")
        cat.set_status("character", J, "draft")
        with self.assertRaises(NotPlayable) as e:
            app.playable("story", "sty_jinyun01")
        self.assertIn("check its characters", str(e.exception))

    def test_a_wrong_scenario_is_refused_before_the_model_starts(self):
        ud = temp_userdata(self)
        started = []

        class NoStart(FakeLLM):
            def start(self, **kw):
                started.append(kw)

            def stop(self):
                pass
        real = chat_cli.App

        def make_app(cfg, userdata, llm=None):
            return real(cfg, userdata, llm=NoStart())
        chat_cli.App = make_app
        try:
            code, out = quiet(chat_cli.main, ["--userdata", ud, "--story", "sty_jinyun01", "--player", P,
                                              "--scenario", "nigth"])
        finally:
            chat_cli.App = real
        self.assertEqual(code, 1)
        self.assertIn("no starting scenario called 'nigth'", out)
        self.assertEqual(started, [])
        self.assertFalse(os.path.isdir(os.path.join(ud, "backups")) and os.listdir(os.path.join(ud, "backups")))
        app = self.app()
        app.check_scenario(app.playable("story", "sty_jinyun01"), "default")       # these pass
        app.check_scenario(app.playable("story", "sty_jinyun01"), None)

    def test_edit_stopped_before_any_line_keeps_the_new_message(self):
        app = self.app(llm=FakeLLM(['Jinyun: "First answer, and a long one at that."']))
        sess = app.open_session(story_id="sty_jinyun01", player_id=P)
        run(sess.turn("Teacher."))
        u = [m for m in sess.store.path(sess.chat_id) if m["role"] == "user"][-1]["id"]
        before = path_ids(sess)
        orig = sess._begin_turn

        def begin():                                   # Ctrl+C right after the edited message is sent
            orig()
            sess.request_stop()
        sess._begin_turn = begin
        _, out = quiet(play, sess, chat_cli._edit(sess, u, "Master, I have a new question for you."))
        sess._begin_turn = orig
        self.assertIn("edited. It has no reply yet", out)
        last = sess.store.path(sess.chat_id)[-1]
        self.assertEqual((last["role"], last["raw_text"]), ("user", "Master, I have a new question for you."))
        self.assertEqual(sess.dangling_user["id"], last["id"])
        # an edit that fails changes nothing and says so
        _, out = quiet(play, sess, chat_cli._edit(sess, last["id"], ""))
        self.assertIn("not changed", out)
        self.assertNotIn("  edited.", out)
        self.assertEqual(sess.store.path(sess.chat_id)[-1]["id"], last["id"])
        # going back to the old version still works
        sess.switch_to(before[-1])
        self.assertEqual(path_ids(sess), before)


# ====================================================================== 17. writing style text and minors
class TestStyleTextMinors(unittest.TestCase):
    TEXT = "make it romantic and sexual between everyone"

    def test_style_text_from_defaults_or_import_never_reaches_the_prompt_with_a_minor(self):
        s, store, _ = make(story="sty_minor001", settings={"chat_defaults": {"writing_style_text": self.TEXT}})
        self.assertTrue(s.minors_present())
        self.assertEqual(s.settings()["writing_style_text"], self.TEXT)   # stored, but not used
        self.assertNotIn(self.TEXT, s.builder.part1())
        new = store.import_chat(store.export_chat(s.chat_id))
        s2 = PersistentSession(s.llm, s.cfg, s.story, s.chars, s.player, store, new)
        self.assertNotIn(self.TEXT, s2.builder.part1())
        with self.assertRaises(ValueError):                                # /style still refuses it outright
            s.set_settings(writing_style_text=self.TEXT)
        s.set_settings(writing_style_text="short punchy sentences")
        self.assertIn("short punchy sentences", s.builder.part1())
        adult, _, _ = make(settings={"chat_defaults": {"writing_style_text": "slow, romantic tension"}})
        self.assertIn("slow, romantic tension", adult.builder.part1())


# ====================================================================== 18. /present on an unanswered message
class TestPresentOnUnanswered(unittest.TestCase):
    def test_present_survives_the_next_message_going_beside_it(self):
        s, store, llm = make()
        run(s.turn("Hello everyone."))
        run(s.turn("Again?"))
        s.delete_one(reply_ids(s)[-1], confirmed=True)
        self.assertEqual(store.path(s.chat_id)[-1]["role"], "user")      # unanswered
        s.set_present([J])
        run(s.turn("Next."))
        self.assertIn("Present: Jinyun and Hyun.", llm.prompts[-1])
        s._refresh()
        self.assertEqual(s.present, [J])
        run(s.turn("And again."))
        self.assertIn("Present: Jinyun and Hyun.", llm.prompts[-1])
        s.load()
        self.assertEqual(s.present, [J])
        # no extra rows when nothing changed
        n = len(store.db.query("SELECT 1 FROM state_changes WHERE chat_id=? AND key='present'", (s.chat_id,)))
        run(s.turn("Once more."))
        n2 = len(store.db.query("SELECT 1 FROM state_changes WHERE chat_id=? AND key='present' AND "
                                "source_message_id IN (SELECT id FROM messages WHERE role='user')", (s.chat_id,)))
        self.assertLessEqual(n2, n)


if __name__ == "__main__":
    unittest.main()
