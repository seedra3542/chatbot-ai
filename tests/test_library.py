"""Phase 4 definitions library: catalog, drafts, pictures, import/export, childlike flags, settings, admin, CLI.
Everything runs on temporary copies of tests/fixtures/userdata; pictures are made with Pillow at test time."""
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from PIL import Image, PngImagePlugin  # noqa: E402

from server.engine import models  # noqa: E402
from server.engine.models import Library, NotPlayable, DefinitionError  # noqa: E402
from server.library import catalog as catmod, images, settings, admin, cli  # noqa: E402
from server.library.catalog import Catalog, InUse, MissingFields, NotFound, ImportRejected  # noqa: E402
from server.library.images import ImageError  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "userdata")
J, S, G, M = "chr_jinyun01", "chr_soha0001", "chr_gwak0001", "chr_minji001"
P = "ply_hyun0001"
IMG_RE = re.compile(r"^img_[0-9a-f]{12}\.png$")


def pic(size=(32, 24), mode="RGB", fmt="PNG", color=(200, 30, 30), **kw):
    b = io.BytesIO()
    Image.new(mode, size, color if mode != "1" else 0).save(b, format=fmt, **kw)
    return b.getvalue()


def snapshot(root):
    """Every file under root with its bytes (to prove nothing changed)."""
    out = {}
    for dp, _, fs in os.walk(root):
        for f in fs:
            p = os.path.join(dp, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = fh.read()
    return out


def json_files(root):
    out = {}
    for dp, _, fs in os.walk(root):
        for f in fs:
            if f.endswith(".json"):
                with open(os.path.join(dp, f), "rb") as fh:
                    out[os.path.relpath(os.path.join(dp, f), root)] = fh.read()
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ud = os.path.join(self.tmp, "userdata")
        shutil.copytree(FIX, self.ud)
        self.chats = {}                                   # (kind, id) -> chat ids
        self.cat = Catalog(self.ud, chats_using=lambda k, i: self.chats.get((k, i), []))
        self.lib = Library(self.ud)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_pic(self, data, name="upload.png"):
        p = os.path.join(self.tmp, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def raw(self, kind, i):
        with open(self.cat._file(kind, i), encoding="utf-8") as f:
            return json.load(f)

    def ready_char(self, name="Baek Ryu", short="Ryu", age=30, **kw):
        return self.cat.create("character", {"name": name, "short_name": short, "age": age, "status": "ready", **kw})


# ====================================================================== images
class TestImages(Base):
    def test_png_jpeg_webp_accepted_and_resaved_as_png(self):
        for fmt, mode in (("PNG", "RGB"), ("PNG", "RGBA"), ("JPEG", "RGB"), ("WEBP", "RGB"), ("PNG", "P"),
                          ("PNG", "L")):
            out = images.decode(pic(fmt=fmt, mode=mode, color=1 if mode in ("P", "L") else (1, 2, 3)))
            im = Image.open(io.BytesIO(out))
            self.assertEqual(im.format, "PNG")
            self.assertIn(im.mode, ("RGB", "RGBA"), (fmt, mode))
            self.assertEqual(im.size, (32, 24))
        rgba = Image.open(io.BytesIO(images.decode(pic(mode="RGBA", color=(1, 2, 3, 100)))))
        self.assertEqual(rgba.mode, "RGBA")

    def test_bad_types_refused(self):
        for fmt in ("GIF", "BMP", "TIFF"):
            with self.assertRaises(ImageError, msg=fmt):
                images.decode(pic(fmt=fmt))
        with self.assertRaises(ImageError):
            images.decode(b"just some text, not a picture")
        with self.assertRaises(ImageError):
            images.decode(b"")

    def test_fake_png_with_garbage_refused(self):
        with self.assertRaises(ImageError):
            images.decode(b"\x89PNG\r\n\x1a\n" + os.urandom(4000))
        good = pic(size=(64, 64))
        with self.assertRaises(ImageError):                       # truncated real PNG
            images.decode(good[:len(good) // 2])
        broken = bytearray(pic(size=(64, 64)))                     # damaged pixel data (CRC check fails)
        idat = broken.find(b"IDAT")
        broken[idat + 8:idat + 20] = b"\x00" * 12
        with self.assertRaises(ImageError):
            images.decode(bytes(broken))

    def test_too_large_file_refused(self):
        with self.assertRaises(ImageError) as cm:
            images.decode(b"\x89PNG\r\n\x1a\n" + b"\0" * images.MAX_BYTES)
        self.assertIn("too large", str(cm.exception))
        p = self.write_pic(b"\0" * (images.MAX_BYTES + 1))
        with self.assertRaises(ImageError):
            images.decode(p)

    def test_too_many_pixels_refused(self):
        with self.assertRaises(ImageError):
            images.decode(pic(size=(4097, 8), mode="L", color=0))
        with self.assertRaises(ImageError):
            images.decode(pic(size=(8, 4097), mode="L", color=0))
        images.decode(pic(size=(4096, 4), mode="L", color=0))       # exactly the limit is fine

    def test_decompression_bomb_refused(self):
        # tiny files that decode to huge images: Pillow's bomb error (over twice the limit) and the warning
        for side in (9000, 6000):
            data = pic(size=(side, side), mode="1")
            self.assertLess(len(data), 2 * 1024 * 1024)
            with self.assertRaises(ImageError, msg=side):
                images.decode(data)
        self.assertEqual(Image.MAX_IMAGE_PIXELS, 4096 * 4096)

    def test_metadata_stripped(self):
        exif = Image.Exif()
        exif[0x010E] = "secret description"       # ImageDescription
        exif[0x0131] = "SomeCamera 1.0"           # Software
        jpg = pic(fmt="JPEG", exif=exif.tobytes())
        self.assertIn("exif", Image.open(io.BytesIO(jpg)).info)
        info = PngImagePlugin.PngInfo()
        info.add_text("Comment", "my home address")
        png = pic(fmt="PNG", pnginfo=info, icc_profile=b"\0" * 128)
        self.assertIn("Comment", Image.open(io.BytesIO(png)).info)
        for data in (jpg, png):
            out = images.decode(data)
            im = Image.open(io.BytesIO(out))
            for k in ("exif", "icc_profile", "Comment", "dpi"):
                self.assertNotIn(k, im.info)
            self.assertNotIn(b"secret", out)
            self.assertNotIn(b"address", out)
            self.assertNotIn(b"eXIf", out)
            self.assertNotIn(b"iCCP", out)

    def test_generated_names_and_upload_name_unused(self):
        p = self.write_pic(pic(), "..%2f..%2fevil name.png")
        d = os.path.join(self.tmp, "def", "images")
        names = {images.import_picture(p, d) for _ in range(5)}
        self.assertEqual(len(names), 5)
        for n in names:
            self.assertRegex(n, IMG_RE)
            self.assertTrue(os.path.isfile(os.path.join(d, n)))
        self.assertEqual(sorted(os.listdir(d)), sorted(names))

    def test_resolve_fallback(self):
        im = {"avatar": "img_aaaaaaaaaaaa.png",
              "expressions": {"neutral": "img_bbbbbbbbbbbb.png", "happy": "img_cccccccccccc.png", "angry": "",
                              "sad": ""}, "gallery": []}
        self.assertEqual(images.resolve(im, "happy"), "img_cccccccccccc.png")
        self.assertEqual(images.resolve(im, "angry"), "img_bbbbbbbbbbbb.png")
        im["expressions"]["neutral"] = ""
        self.assertEqual(images.resolve(im, "sad"), "img_aaaaaaaaaaaa.png")
        im["avatar"] = ""
        self.assertIsNone(images.resolve(im, "sad"))
        self.assertIsNone(images.resolve({}, "happy"))
        self.assertIsNone(images.resolve({"avatar": "../../etc/passwd"}))


# ====================================================================== pictures on definitions
class TestPictures(Base):
    def test_avatar_expressions_gallery_cover(self):
        c = self.ready_char()
        a = self.cat.add_picture("character", c, self.write_pic(pic()), "avatar")
        h = self.cat.add_picture("character", c, pic(color=(0, 255, 0)), "expression:happy")
        g1 = self.cat.add_picture("character", c, pic(fmt="JPEG"), "gallery")
        g2 = self.cat.add_picture("character", c, pic(fmt="WEBP"), "gallery")
        d = self.cat.get("character", c)
        self.assertEqual(d["images"]["avatar"], a)
        self.assertEqual(d["images"]["expressions"]["happy"], h)
        self.assertEqual(d["images"]["gallery"], [g1, g2])
        self.assertTrue(self.cat.picture_path("character", c, "happy").endswith(h))
        self.assertTrue(self.cat.picture_path("character", c, "angry").endswith(a))   # neutral empty -> avatar
        s = self.cat.create("story", {"title": "T", "character_ids": [c]})
        cov = self.cat.add_picture("story", s, pic(), "cover")
        self.assertEqual(self.cat.get("story", s)["images"]["cover"], cov)
        pa = self.cat.add_picture("persona", P, pic(), "avatar")
        self.assertEqual(self.lib.player(P).images["avatar"], pa)
        with self.assertRaises(ImageError):
            self.cat.add_picture("persona", P, pic(), "gallery")
        with self.assertRaises(ImageError):
            self.cat.add_picture("story", s, pic(), "avatar")
        with self.assertRaises(ImageError):
            self.cat.add_picture("character", c, pic(), "expression:smug")

    def test_bad_picture_changes_nothing(self):
        c = self.ready_char()
        before = snapshot(self.ud)
        with self.assertRaises(ImageError):
            self.cat.add_picture("character", c, b"\x89PNG\r\n\x1a\ngarbage", "avatar")
        self.assertEqual(snapshot(self.ud), before)

    def test_replace_and_remove_delete_files_only_when_unused(self):
        c = self.ready_char()
        idir = os.path.join(self.cat.dir("character", c), "images")
        a1 = self.cat.add_picture("character", c, pic(), "avatar")
        a2 = self.cat.add_picture("character", c, pic(color=(1, 1, 1)), "avatar")
        self.assertFalse(os.path.exists(os.path.join(idir, a1)))         # replaced, unused -> deleted
        self.cat.use_picture("character", c, a2, "expression:neutral")     # shared by two slots
        self.assertEqual(self.cat.remove_picture("character", c, "avatar"), [])
        self.assertTrue(os.path.exists(os.path.join(idir, a2)))            # still used by neutral
        self.assertEqual(self.cat.remove_picture("character", c, "expression:neutral"), [a2])
        self.assertFalse(os.path.exists(os.path.join(idir, a2)))
        self.assertIsNone(self.cat.picture_path("character", c, "happy"))  # placeholder
        g = self.cat.add_picture("character", c, pic(), "gallery")
        self.cat.add_picture("character", c, pic(), "gallery")
        self.cat.remove_picture("character", c, "gallery", g)
        self.assertEqual(len(self.cat.get("character", c)["images"]["gallery"]), 1)
        with self.assertRaises(ImageError):
            self.cat.use_picture("character", c, "img_000000000000.png", "avatar")

    def test_add_picture_rolls_back_when_saving_fails(self):
        c = self.ready_char()
        before = snapshot(self.ud)
        with mock.patch.object(models, "write_json_atomic", side_effect=OSError("disk full")), \
                mock.patch.object(catmod, "write_json_atomic", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.cat.add_picture("character", c, pic(), "avatar")
        self.assertEqual(snapshot(self.ud), before)


# ====================================================================== catalog: create / edit / drafts
class TestCatalogBasics(Base):
    def test_schema1_fixtures_load_unchanged_and_save_as_schema2(self):
        before = snapshot(self.ud)
        names = {s["id"] for s in self.cat.list(include_archived=True)}
        self.assertTrue({J, S, G, M, P, "sty_namgung1", "sty_jinyun01", "sty_minor001"} <= names)
        self.assertEqual(self.cat.get("character", J)["short_description"],
                         self.lib.character(J).short_description)
        st = self.cat.get("story", "sty_namgung1")
        self.assertEqual(st["starting_scenarios"][0]["id"], "default")
        self.assertIn("Morning bells", st["starting_scenarios"][0]["text"])
        self.assertEqual(self.cat.get("lore", "lor_gate0001")["title"], "east gate")
        self.cat.flagged()
        self.cat.search("namgung")
        self.assertEqual(snapshot(self.ud), before, "reading must not rewrite files")
        self.assertEqual(self.raw("character", J)["schema_version"], 1)
        self.cat.update("character", J, {"tags": ["Mentor"]})
        r = self.raw("character", J)
        self.assertEqual(r["schema_version"], 2)
        self.assertNotIn("summary", r)
        self.assertEqual(r["short_description"], "strict sword master of the Namgung Family, Hyun's teacher")
        self.assertTrue(r["created"] and r["updated"])
        self.assertEqual(self.lib.character(J).tags, ["Mentor"])
        self.cat.update("story", "sty_namgung1", {"tone": "warm"})
        r = self.raw("story", "sty_namgung1")
        self.assertEqual(r["schema_version"], 2)
        self.assertNotIn("opening_scene", r)
        self.assertIn("Morning bells", self.lib.story("sty_namgung1").opening_scene)
        self.cat.update("lore", "lor_gate0001", {"title": "Gate password"})
        with open(os.path.join(self.cat.dir("story", "sty_namgung1"), "lorebook.json"), encoding="utf-8") as f:
            lb = json.load(f)
        self.assertEqual(lb["schema_version"], 2)
        self.assertEqual({e["id"] for e in lb["entries"]}, {"lor_tourn001", "lor_gate0001", "lor_sect0001"})
        self.assertEqual([e.title for e in self.lib.story("sty_namgung1").lore if e.id == "lor_gate0001"],
                         ["Gate password"])
        p = self.cat.update("persona", P, {"description": "a stubborn newcomer"})
        self.assertEqual(p["schema_version"], 2)
        self.assertEqual(self.lib.player(P).description, "a stubborn newcomer")

    def test_real_userdata_loads_without_writing(self):
        real = os.path.join(os.path.dirname(__file__), "..", "userdata")
        if not os.path.isdir(os.path.join(real, "characters")):
            self.skipTest("no userdata")
        ro = Catalog(real, chats_using=lambda k, i: [])
        defs = json_files(real)
        items = ro.list(include_archived=True)
        self.assertFalse([s for s in items if s.get("error")])
        ro.flagged()
        after = json_files(real)
        self.assertEqual(defs, after)

    def test_character_draft_cannot_play_and_ready_needs_age(self):
        c = self.cat.create("character", {})
        self.assertRegex(c, r"^chr_[0-9a-f]{12}$")
        d = self.cat.get("character", c)
        self.assertEqual((d["status"], d["schema_version"], d["age"]), ("draft", 2, None))
        with self.assertRaises(NotPlayable):
            self.lib.character(c)
        with self.assertRaises(MissingFields) as cm:
            self.cat.set_status("character", c, "ready")
        self.assertEqual(cm.exception.missing, ["name", "short_name", "age"])
        self.cat.update("character", c, {"name": "Baek Ryu"})
        with self.assertRaises(MissingFields) as cm:
            self.cat.set_status("character", c, "ready")
        self.assertEqual(cm.exception.missing, ["age"])                      # short name comes from the name
        self.assertEqual(self.cat.get("character", c)["status"], "draft")    # refused change wrote nothing
        for bad in ("27", 27.0, True, -1, None if False else [27]):
            with self.assertRaises(DefinitionError, msg=repr(bad)):
                self.cat.update("character", c, {"age": bad})
        self.cat.update("character", c, {"age": 27})
        with self.assertRaises(NotPlayable):
            self.lib.character(c)                                           # still a draft until marked ready
        self.cat.set_status("character", c, "ready")
        self.assertEqual(self.lib.character(c).age, 27)
        with self.assertRaises(MissingFields):                              # ready cards keep their age
            self.cat.update("character", c, {"age": None})
        self.cat.update("character", c, {"age": None, "status": "draft"})
        with self.assertRaises(NotPlayable):
            self.lib.character(c)

    def test_field_checks(self):
        c = self.ready_char()
        before = self.raw("character", c)
        for ch in ({"images": {}}, {"archived": True}, {"id": "chr_other000001"}, {"schema_version": 1},
                   {"childlike": False}, {"nonsense": 1}, {"tags": "notalist"}, {"tags": [1, 2]},
                   {"short_name": "Ryu (the blade)"}, {"name": "x" * 500}, {"status": "published"},
                   {"name": 5}):
            with self.assertRaises(DefinitionError, msg=ch):
                self.cat.update("character", c, ch)
        self.assertEqual(self.raw("character", c), before)
        with self.assertRaises(DefinitionError):
            self.cat.update("persona", P, {"name": "Hyun (copy)"})
        with self.assertRaises(DefinitionError):
            self.cat.get("character", "chr_../../x")
        with self.assertRaises(DefinitionError):
            self.cat.get("character", "ply_hyun0001")
        with self.assertRaises(NotFound):
            self.cat.get("character", "chr_000000000000")

    def test_old_card_without_age_opens_as_draft(self):
        r = self.raw("character", G)
        del r["age"]
        models.write_json_atomic(self.cat._file("character", G), r)
        with self.assertRaises(DefinitionError):
            self.lib.character(G)
        d = self.cat.get("character", G)
        self.assertEqual((d["status"], d["age"]), ("draft", None))
        self.assertEqual(self.cat.missing("character", G), ["age"])
        self.cat.update("character", G, {"age": 61, "status": "ready"})
        self.assertEqual(self.lib.character(G).age, 61)

    def test_persona_create_and_ready(self):
        p = self.cat.create("persona", {"name": "Mara"})
        with self.assertRaises(NotPlayable):
            self.lib.player(p)
        with self.assertRaises(MissingFields) as cm:
            self.cat.set_status("persona", p, "ready")
        self.assertEqual(cm.exception.missing, ["age"])
        self.cat.update("persona", p, {"age": 22, "status": "ready", "abilities": "archery"})
        self.assertEqual(self.lib.player(p).abilities, "archery")

    def test_story_ready_rules_and_characters_must_be_playable(self):
        s = self.cat.create("story", {})
        with self.assertRaises(MissingFields) as cm:
            self.cat.set_status("story", s, "ready")
        self.assertEqual(cm.exception.missing, ["title", "character_ids"])
        with self.assertRaises(DefinitionError):
            self.cat.update("story", s, {"character_ids": ["chr_000000000000"]})     # unknown character
        draft_c = self.cat.create("character", {"name": "Draft Person"})
        self.cat.update("story", s, {"title": "Night Market", "character_ids": [J, draft_c], "status": "ready",
                                     "player_roles": {J: "student"}})
        with self.assertRaises(NotPlayable):
            self.lib.story(s)                                                         # one character is a draft
        self.cat.update("character", draft_c, {"age": 40, "status": "ready"})
        st = self.lib.story(s)
        self.assertEqual(st.character_ids, [J, draft_c])
        self.cat.archive("character", draft_c)
        with self.assertRaises(NotPlayable):
            self.lib.story(s)
        self.cat.restore("character", draft_c)
        self.lib.story(s)
        with self.assertRaises(DefinitionError):
            self.cat.update("story", s, {"mode": "character"})                        # two characters
        with self.assertRaises(DefinitionError):
            self.cat.update("story", s, {"player_roles": {G: "x"}})                   # not in the story
        self.cat.update("story", s, {"starting_scenarios": [
            {"id": "night", "name": "At night", "text": "**Lanterns.**", "present": [J], "state": {"date": "Day 2"}}],
            "panel_fields": [{"key": "date", "label": "Date", "start": "Day 1", "place": "status", "kind": "text"}]})
        st = self.lib.story(s)
        self.assertEqual([x["id"] for x in st.starting_scenarios], ["default", "night"])
        for bad in ([{"id": "Bad Id"}], [{"id": "a", "present": [G]}], "x"):
            with self.assertRaises(DefinitionError):
                self.cat.update("story", s, {"starting_scenarios": bad})
        for bad in ([{"key": "Date"}], [{"key": "a", "kind": "graph"}], [{"key": "a"}, {"key": "a"}]):
            with self.assertRaises(DefinitionError):
                self.cat.update("story", s, {"panel_fields": bad})
        self.cat.update("story", s, {"character_ids": [J]})          # dropping a character drops its role too
        self.assertEqual(self.cat.get("story", s)["player_roles"], {J: "student"})

    def test_archive_restore_and_list_filters(self):
        c = self.ready_char()
        d = self.cat.create("character", {"name": "Half Done"})
        ids = lambda **kw: {x["id"] for x in self.cat.list("character", **kw)}  # noqa: E731
        self.assertTrue({c, d} <= ids())
        self.assertNotIn(d, ids(include_drafts=False))
        self.cat.archive("character", c)
        self.assertNotIn(c, ids())
        self.assertIn(c, ids(include_archived=True))
        with self.assertRaises(NotPlayable):
            self.lib.character(c)
        self.cat.restore("character", c)
        self.assertEqual(self.lib.character(c).id, c)
        self.cat.archive("persona", P)
        with self.assertRaises(NotPlayable):
            self.lib.player(P)
        self.cat.archive("story", "sty_jinyun01")
        with self.assertRaises(NotPlayable):
            self.lib.story("sty_jinyun01")
        self.assertIsNotNone(self.lib.story("sty_jinyun01", allow_draft=True))
        # a broken file is listed with an error, not silently skipped
        os.makedirs(self.cat.dir("character", "chr_broken000001"))
        with open(self.cat._file("character", "chr_broken000001"), "w") as f:
            f.write("{not json")
        bad = [x for x in self.cat.list("character") if x["id"] == "chr_broken000001"]
        self.assertTrue(bad and "error" in bad[0])

    def test_create_rolls_back_when_saving_fails(self):
        before = snapshot(self.ud)
        with mock.patch.object(catmod, "write_json_atomic", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.cat.create("character", {"name": "Ghost"})
        self.assertEqual(snapshot(self.ud), before)
        self.assertEqual(sorted(os.listdir(os.path.join(self.ud, "characters"))), sorted([J, S, G, M]))


# ====================================================================== duplicate / delete / search
class TestDuplicateDeleteSearch(Base):
    def test_duplicate_character_with_pictures(self):
        c = self.ready_char(tags=["Sword"])
        a = self.cat.add_picture("character", c, pic(), "avatar")
        self.cat.use_picture("character", c, a, "expression:neutral")
        g = self.cat.add_picture("character", c, pic(color=(9, 9, 9)), "gallery")
        n = self.cat.duplicate("character", c)
        self.assertNotEqual(n, c)
        d0, d1 = self.cat.get("character", c), self.cat.get("character", n)
        self.assertEqual(d1["name"], "Baek Ryu (copy)")
        self.assertEqual(d1["short_name"], "Ryu")
        self.assertEqual(d1["tags"], ["Sword"])
        self.assertNotIn(d1["images"]["avatar"], (a, g))
        self.assertEqual(d1["images"]["avatar"], d1["images"]["expressions"]["neutral"])   # shared stays shared
        self.assertRegex(d1["images"]["gallery"][0], IMG_RE)
        ndir = os.path.join(self.cat.dir("character", n), "images")
        self.assertEqual(len(os.listdir(ndir)), 2)
        self.assertEqual(d0["images"]["avatar"], a)
        self.assertTrue(self.lib.character(n).playable)

    def test_duplicate_persona_story_and_lore(self):
        p = self.cat.duplicate("persona", P)
        self.assertEqual(self.cat.get("persona", p)["name"], "Hyun copy")
        self.lib.player(p)
        s = self.cat.duplicate("story", "sty_namgung1")
        d = self.cat.get("story", s)
        self.assertEqual(d["title"], "Autumn in Namgung (copy)")
        self.assertEqual(d["character_ids"], [J, S, G])
        new_lore = [e["id"] for e in self.cat.list("lore", story_id=s)]
        self.assertEqual(len(new_lore), 3)
        self.assertFalse(set(new_lore) & {"lor_tourn001", "lor_gate0001", "lor_sect0001"})
        self.assertEqual(len(self.lib.story(s).lore), 3)
        lo = self.cat.duplicate("lore", "lor_gate0001")
        self.assertEqual(self.cat.get("lore", lo)["title"], "east gate (copy)")
        self.assertEqual(self.cat.get("lore", lo)["story_id"], "sty_namgung1")

    def test_duplicate_rolls_back(self):
        c = self.ready_char()
        self.cat.add_picture("character", c, pic(), "avatar")
        before = snapshot(self.ud)
        with mock.patch.object(catmod, "write_json_atomic", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.cat.duplicate("character", c)
        self.assertEqual(snapshot(self.ud), before)

    def test_delete_in_use(self):
        self.chats[("story", "sty_namgung1")] = [3, 7]
        self.chats[("persona", P)] = [3]
        before = snapshot(self.ud)
        with self.assertRaises(InUse) as cm:
            self.cat.delete("story", "sty_namgung1")
        self.assertEqual(cm.exception.chat_ids, [3, 7])
        with self.assertRaises(InUse) as cm:
            self.cat.delete("persona", P)
        self.assertEqual(cm.exception.chat_ids, [3])
        with self.assertRaises(InUse) as cm:                 # Soha: in sty_namgung1, which has chats
            self.cat.delete("character", S)
        self.assertEqual((cm.exception.chat_ids, cm.exception.stories), ([3, 7], ["sty_namgung1"]))
        with self.assertRaises(InUse) as cm:                 # Minji: in a story without chats
            self.cat.delete("character", M)
        self.assertEqual((cm.exception.chat_ids, cm.exception.stories), ([], ["sty_minor001"]))
        self.assertEqual(snapshot(self.ud), before)
        self.cat.archive("story", "sty_namgung1")             # what the caller offers instead

    def test_delete_unused(self):
        c = self.ready_char()
        self.cat.add_picture("character", c, pic(), "avatar")
        folder = self.cat.dir("character", c)
        self.cat.delete("character", c)
        self.assertFalse(os.path.exists(folder))
        self.assertEqual([n for n in os.listdir(os.path.dirname(folder)) if n.startswith(".")], [])
        with self.assertRaises(NotFound):
            self.cat.delete("character", c)
        self.cat.delete("story", "sty_minor001")
        self.cat.delete("character", M)                       # no longer used by any story
        self.cat.delete("lore", "lor_tourn001")
        self.assertEqual({e.id for e in self.lib.story("sty_namgung1").lore}, {"lor_gate0001", "lor_sect0001"})
        with self.assertRaises(DefinitionError):
            self.cat.delete("character", "chr_..")
        self.assertTrue(os.path.isdir(os.path.join(self.ud, "characters", J)))

    def test_default_chats_using_reads_the_database(self):
        from server.memory.db import Database
        from server.memory.store import ChatStore
        db = Database(os.path.join(self.ud, "mimir.db"))
        try:
            cid = ChatStore(db).create_chat("sty_namgung1", P)
        finally:
            db.close()
        cat = Catalog(self.ud)
        with self.assertRaises(InUse) as cm:
            cat.delete("story", "sty_namgung1")
        self.assertEqual(cm.exception.chat_ids, [cid])
        with self.assertRaises(InUse):
            cat.delete("persona", P)
        with self.assertRaises(InUse):
            cat.delete("character", G)
        cat.delete("story", "sty_jinyun01")                    # no chats

    def test_search(self):
        a = self.ready_char("Iron Lotus", "Lotus", tags=["Assassin"], short_description="quiet poisoner")
        self.ready_char("Pale Crane", "Crane", full_description="Trained beside the iron lotus sect.")
        r = self.cat.search("LOTUS")
        self.assertEqual(r[0]["id"], a)
        self.assertEqual(len(r), 2)
        self.assertEqual([x["id"] for x in self.cat.search("assassin")], [a])
        self.assertEqual([x["id"] for x in self.cat.search("poisoner")], [a])
        self.assertEqual(self.cat.search("lotus nothinghere"), [])
        self.assertEqual(self.cat.search("   "), [])
        self.cat.archive("character", a)
        self.assertNotIn(a, [x["id"] for x in self.cat.search("lotus")])
        self.assertIn(a, [x["id"] for x in self.cat.search("lotus", include_archived=True)])
        self.assertEqual([x["id"] for x in self.cat.search("password", kind="lore")], ["lor_gate0001"])
        self.assertEqual([x["id"] for x in self.cat.search("autumn", kind="story")], ["sty_namgung1"])
        self.assertEqual([x["id"] for x in self.cat.search("hyun", kind="persona")], [P])


# ====================================================================== lore
class TestLore(Base):
    def test_lore_lifecycle(self):
        s = "sty_namgung1"
        with self.assertRaises(DefinitionError):
            self.cat.create("lore", {"title": "x"})                          # needs a story
        lo = self.cat.create("lore", {"title": "Well", "keywords": ["well"], "text": "The well is dry.",
                                      "known_by": [J]}, story_id=s)
        self.assertRegex(lo, r"^lor_[0-9a-f]{12}$")
        self.assertIn(lo, [e.id for e in self.lib.story(s).lore])
        self.cat.update("lore", lo, {"enabled": False})
        self.assertNotIn(lo, [e.id for e in self.lib.story(s).lore])
        self.cat.update("lore", lo, {"enabled": True})
        for bad in ({"known_by": "J"}, {"known_by": ["Jinyun"]}, {"always_on": "yes"}, {"id": "lor_x"},
                    {"keywords": "well"}):
            with self.assertRaises(DefinitionError, msg=bad):
                self.cat.update("lore", lo, bad)
        self.cat.archive("lore", lo)
        self.assertNotIn(lo, [e.id for e in self.lib.story(s).lore])
        self.assertNotIn(lo, [e["id"] for e in self.cat.list("lore", story_id=s)])
        self.cat.restore("lore", lo)
        with self.assertRaises(DefinitionError):
            self.cat.set_status("lore", lo, "draft")
        out = self.cat.export("lore", lo, os.path.join(self.tmp, "lore.zip"))
        target = self.cat.create("story", {"title": "Other", "character_ids": [G], "status": "ready"})
        res = self.cat.import_file(out, story_id=target)
        self.assertEqual(len(res["lore"]), 1)
        self.assertNotEqual(res["lore"][0], lo)
        e = self.cat.get("lore", res["lore"][0])
        self.assertEqual((e["title"], e["story_id"], e["known_by"]), ("Well", target, []))   # J not in target
        self.assertTrue(res["warnings"])
        with self.assertRaises(ImportRejected):
            self.cat.import_file(out)                                         # no target story
        self.cat.delete("lore", lo)
        with self.assertRaises(NotFound):
            self.cat.get("lore", lo)


# ====================================================================== childlike review
class TestChildlike(Base):
    def test_flagged_list_and_no_setting_clears_it(self):
        c = self.ready_char("Lia Moon", "Lia", age=300, appearance="an ancient spirit who looks like a child")
        p = self.cat.create("persona", {"name": "Kit", "age": 25, "appearance": "has the body of a child",
                                        "status": "ready"})
        flagged = {(f["kind"], f["id"]): f for f in self.cat.flagged()}
        self.assertIn(("character", c), flagged)
        self.assertIn("looks like a child", flagged[("character", c)]["phrases"])
        self.assertIn(("persona", p), flagged)
        self.assertNotIn(("character", J), flagged)
        self.assertTrue(self.lib.character(c).is_minor)                  # counts as under 18 whatever the age
        self.assertTrue(self.lib.player(p).is_minor)
        # the flag is never stored, and no field or setting can clear it
        self.assertNotIn("childlike", json.dumps(self.raw("character", c)))
        for ch in ({"childlike": False}, {"flags": []}, {"is_minor": False}, {"age_override": 300}):
            with self.assertRaises(DefinitionError):
                self.cat.update("character", c, ch)
        for ch in ({"childlike_override": True}, {"allow_flagged": True}, {"chat_defaults": {"childlike": False}}):
            with self.assertRaises(settings.SettingsError):
                settings.save_settings(self.ud, ch)
        settings.set_adult_confirmed(self.ud, True)
        self.assertTrue(self.lib.character(c).is_minor)
        self.assertIn(("character", c), {(f["kind"], f["id"]) for f in self.cat.flagged()})
        # editing the card is the only way to clear it
        self.cat.update("character", c, {"appearance": "an ancient spirit in the shape of a tall woman"})
        self.assertNotIn(("character", c), {(f["kind"], f["id"]) for f in self.cat.flagged()})
        self.assertFalse(self.lib.character(c).is_minor)

    def test_import_keeps_flag(self):
        c = self.ready_char("Lia Moon", "Lia", age=300, personality="behaves like a child")
        out = self.cat.export("character", c, os.path.join(self.tmp, "lia.zip"))
        res = self.cat.import_file(out)
        self.assertIn(("character", res["id"]), {(f["kind"], f["id"]) for f in self.cat.flagged()})


# ====================================================================== export / import
class TestExportImport(Base):
    def zip_with(self, entries, name="x.zip"):
        p = os.path.join(self.tmp, name)
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
            for n, b in entries.items():
                z.writestr(n, b)
        return p

    def card(self, **kw):
        d = {"schema_version": 2, "id": "chr_aaaa0001", "status": "ready", "name": "Ama Ren", "short_name": "Ama",
             "age": 33, "images": {"avatar": "a.png", "expressions": {}, "gallery": []}}
        d.update(kw)
        return json.dumps(d).encode()

    def assert_nothing_written(self, before):
        self.assertEqual(snapshot(self.ud), before)

    def test_character_roundtrip_with_pictures(self):
        c = self.ready_char(tags=["Sword"], greeting="Hm.")
        a = self.cat.add_picture("character", c, pic(), "avatar")
        h = self.cat.add_picture("character", c, pic(color=(0, 0, 255)), "expression:happy")
        idir = os.path.join(self.cat.dir("character", c), "images")
        with open(os.path.join(idir, "img_ffffffffffff.png"), "wb") as f:     # stray, unreferenced file
            f.write(pic())
        out = self.cat.export("character", c, os.path.join(self.tmp, "out", "ryu.zip"))
        with zipfile.ZipFile(out) as z:
            names = sorted(z.namelist())
        self.assertEqual(names, sorted(["mimir_export.json", "character.json", f"images/{a}", f"images/{h}"]))
        res = self.cat.import_file(out)
        n = res["id"]
        self.assertNotEqual(n, c)
        self.assertEqual(res["status"], "ready")
        d0, d1 = self.cat.get("character", c), self.cat.get("character", n)
        for k in ("name", "short_name", "age", "tags", "greeting"):
            self.assertEqual(d0[k], d1[k])
        self.assertNotIn(d1["images"]["avatar"], (a, h))
        self.assertRegex(d1["images"]["expressions"]["happy"], IMG_RE)
        self.assertEqual(len(os.listdir(os.path.join(self.cat.dir("character", n), "images"))), 2)
        self.assertTrue(self.lib.character(n).playable)
        # import twice -> two more new ids
        self.assertNotEqual(self.cat.import_file(out)["id"], n)

    def test_bare_json_import_and_schema1(self):
        bare = self.cat.export("character", J, os.path.join(self.tmp, "j.json"))
        res = self.cat.import_file(bare)
        self.assertEqual((res["kind"], res["status"]), ("character", "ready"))
        self.assertNotEqual(res["id"], J)
        res1 = self.cat.import_file(os.path.join(FIX, "characters", G, "character.json"))   # schema 1 file
        d = self.cat.get("character", res1["id"])
        self.assertEqual((d["schema_version"], d["status"], d["short_description"]),
                         (2, "ready", "loud, greedy treasurer of the Namgung Family"))
        self.assertEqual(self.raw("character", res1["id"])["schema_version"], 2)
        res2 = self.cat.import_file(os.path.join(FIX, "players", P, "profile.json"))
        self.assertEqual(res2["kind"], "persona")
        self.lib.player(res2["id"])
        res3 = self.cat.import_file(os.path.join(FIX, "stories", "sty_jinyun01", "story.json"))
        self.assertEqual(self.cat.get("story", res3["id"])["character_ids"], [J])        # linked to existing
        self.assertTrue(any("existing character" in w for w in res3["warnings"]))

    def test_missing_age_imports_as_draft(self):
        p = self.zip_with({"character.json": self.card(age=None), "images/a.png": pic()})
        res = self.cat.import_file(p)
        d = self.cat.get("character", res["id"])
        self.assertEqual((res["status"], d["status"], d["age"]), ("draft", "draft", None))
        with self.assertRaises(NotPlayable):
            self.lib.character(res["id"])
        j = os.path.join(self.tmp, "noage.json")
        with open(j, "wb") as f:
            f.write(self.card(age="twenty"))
        res = self.cat.import_file(j)
        self.assertIsNone(self.cat.get("character", res["id"])["age"])
        self.assertEqual(res["status"], "draft")
        with open(j, "wb") as f:
            f.write(self.card(status="draft"))
        self.assertEqual(self.cat.import_file(j)["status"], "draft")                     # drafts stay drafts

    def test_story_with_characters_remaps_ids(self):
        s = "sty_namgung1"
        self.cat.update("story", s, {"starting_scenarios": [
            {"id": "default", "name": "Default", "text": "**Bells.**", "present": [J, S], "state": {}}]})
        self.cat.add_picture("character", J, pic(), "avatar")
        self.cat.add_picture("story", s, pic(), "cover")
        out = self.cat.export("story", s, os.path.join(self.tmp, "story.zip"), with_characters=True)
        with zipfile.ZipFile(out) as z:
            names = set(z.namelist())
        self.assertIn("lorebook.json", names)
        self.assertIn(f"characters/{J}/character.json", names)
        self.assertTrue(any(n.startswith(f"characters/{J}/images/img_") for n in names))
        before_chars = set(os.listdir(os.path.join(self.ud, "characters")))
        res = self.cat.import_file(out)
        self.assertEqual(len(res["characters"]), 3)
        new_chars = set(os.listdir(os.path.join(self.ud, "characters"))) - before_chars
        self.assertEqual(new_chars, set(res["characters"]))
        st = self.cat.get("story", res["id"])
        self.assertEqual(set(st["character_ids"]), new_chars)
        self.assertFalse({J, S, G} & set(st["character_ids"]))
        self.assertEqual(set(st["player_roles"]), new_chars)
        self.assertFalse({J, S, G} & set(st["starting_scenarios"][0]["present"]))
        self.assertEqual(len(st["starting_scenarios"][0]["present"]), 2)
        self.assertRegex(st["images"]["cover"], IMG_RE)
        lore = {e["id"]: e for e in self.cat.list("lore", story_id=res["id"])}
        self.assertEqual(len(lore), 3)
        self.assertEqual(set(res["lore"]), set(lore))
        gate = [self.cat.get("lore", i) for i in lore if self.cat.get("lore", i)["title"] == "east gate"][0]
        self.assertEqual(len(gate["known_by"]), 2)
        self.assertTrue(set(gate["known_by"]) <= new_chars)
        played = self.lib.story(res["id"])
        self.assertEqual(len(played.lore), 3)
        new_j = [c for c in st["character_ids"] if self.cat.get("character", c)["short_name"] == "Jinyun"][0]
        self.assertTrue(self.cat.get("character", new_j)["images"]["avatar"])

    def test_story_without_characters(self):
        out = self.cat.export("story", "sty_namgung1", os.path.join(self.tmp, "s.zip"))
        with zipfile.ZipFile(out) as z:
            self.assertFalse([n for n in z.namelist() if n.startswith("characters/")])
        res = self.cat.import_file(out)
        self.assertEqual(self.cat.get("story", res["id"])["character_ids"], [J, S, G])
        self.assertEqual(res["characters"], [])

    def test_unsafe_zips_rejected_and_nothing_written(self):
        before = snapshot(self.ud)
        good = {"character.json": self.card(), "images/a.png": pic()}
        bad_sets = [
            {**good, "../evil.json": b"{}"},
            {**good, "images/../../evil.png": pic()},
            {"/abs/character.json": self.card()},
            {**good, "C:/x.png": pic()},
            {**good, "images\\..\\x.png": pic()},
            {**good, "notes.txt": b"hello"},
            {**good, "characters/chr_aaaa0001/character.json": self.card()},     # bundled chars only in stories
            {**good, "profile.json": b"{}"},                                    # two main files
            {"images/a.png": pic()},                                            # no main file
            {"character.json": self.card(), "images/a.png": b"\x89PNG\r\n\x1a\nGARBAGE"},   # bad picture
            {"character.json": self.card(), "images/a.png": pic(fmt="GIF")},
            {"character.json": self.card(), "images/a.gif": pic(fmt="GIF")},
            {"character.json": self.card(), "images/b.png": pic(size=(9000, 9000), mode="1")},   # bomb
            {"character.json": b"[1, 2]"},
            {"character.json": b"{not json"},
            {"character.json": self.card(schema_version=7)},
            {"character.json": self.card(short_name="Ama (x)")},
            {"mimir_export.json": json.dumps({"format": "mimir-export", "kind": "story"}).encode(), **good},
        ]
        for n, entries in enumerate(bad_sets):
            with self.assertRaises(ImportRejected, msg=str(list(entries))):
                self.cat.import_file(self.zip_with(entries, f"bad{n}.zip"))
        self.assert_nothing_written(before)
        with open(os.path.join(self.tmp, "junk.zip"), "wb") as f:
            f.write(b"PK\x03\x04" + os.urandom(200))
        with self.assertRaises(ImportRejected):
            self.cat.import_file(os.path.join(self.tmp, "junk.zip"))
        self.assert_nothing_written(before)

    def test_oversize_zips_rejected(self):
        before = snapshot(self.ud)
        big = self.zip_with({"character.json": self.card(), "images/a.png": b"\0" * (images.MAX_BYTES + 1)})
        with self.assertRaises(ImportRejected):
            self.cat.import_file(big)
        with mock.patch.object(catmod, "ZIP_MAX_TOTAL", 4000):
            p = self.zip_with({"character.json": self.card(), "images/a.png": pic(size=(300, 300)),
                               "images/b.png": b"\0" * 5000})
            with self.assertRaises(ImportRejected) as cm:
                self.cat.import_file(p)
            self.assertIn("too large", str(cm.exception))
        with mock.patch.object(catmod, "ZIP_MAX_ENTRIES", 3):
            p = self.zip_with({"character.json": self.card(), **{f"images/{i}.png": pic() for i in range(4)}})
            with self.assertRaises(ImportRejected):
                self.cat.import_file(p)
        huge_json = os.path.join(self.tmp, "huge.json")
        with open(huge_json, "wb") as f:
            f.write(b" " * (catmod.JSON_MAX + 1))
        with self.assertRaises(ImportRejected):
            self.cat.import_file(huge_json)
        self.assert_nothing_written(before)

    def test_lying_zip_header_is_caught_while_reading(self):
        p = self.zip_with({"character.json": self.card(), "images/a.png": b"\0" * 5000})
        real_infolist = zipfile.ZipFile.infolist

        def lying(zf):
            out = real_infolist(zf)
            for i in out:
                if i.filename == "images/a.png":
                    i.file_size = 10                 # header says 10 bytes; it really unpacks to 5000
            return out
        before = snapshot(self.ud)
        with mock.patch.object(catmod, "ZIP_MAX_TOTAL", 3000), mock.patch.object(zipfile.ZipFile, "infolist", lying):
            with self.assertRaises(ImportRejected):
                self.cat.import_file(p)
        self.assert_nothing_written(before)

    def test_invalid_bundled_character_rejects_whole_story(self):
        out = self.cat.export("story", "sty_namgung1", os.path.join(self.tmp, "s.zip"), with_characters=True)
        with zipfile.ZipFile(out) as z:
            entries = {n: z.read(n) for n in z.namelist()}
        entries[f"characters/{G}/character.json"] = self.card(id=G, short_name="Bad (name)")
        before = snapshot(self.ud)
        with self.assertRaises(ImportRejected):
            self.cat.import_file(self.zip_with(entries, "s2.zip"))
        self.assert_nothing_written(before)

    def test_import_write_failure_rolls_back(self):
        out = self.cat.export("story", "sty_namgung1", os.path.join(self.tmp, "s.zip"), with_characters=True)
        before = snapshot(self.ud)
        calls = {"n": 0}
        real = catmod.write_json_atomic

        def flaky(path, data):
            calls["n"] += 1
            if calls["n"] == 3:
                raise OSError("disk full")
            return real(path, data)
        with mock.patch.object(catmod, "write_json_atomic", flaky):
            with self.assertRaises(OSError):
                self.cat.import_file(out)
        self.assert_nothing_written(before)


# ====================================================================== settings and admin
class TestSettings(Base):
    def test_defaults_when_missing(self):
        s = settings.load_settings(self.ud)
        self.assertEqual(s, settings.DEFAULTS)
        self.assertFalse(s["adult_confirmed"])
        self.assertEqual(settings.chat_defaults(self.ud)["length"], "normal")
        self.assertIsNone(settings.chat_defaults(self.ud)["innocence"])
        self.assertFalse(os.path.exists(os.path.join(self.ud, "settings.json")))

    def test_save_validates_and_merges(self):
        s = settings.save_settings(self.ud, {"slash_commands": {"/night": "(the next scene should be at night)"},
                                             "chat_defaults": {"length": "short"}})
        self.assertEqual(s["chat_defaults"]["length"], "short")
        self.assertEqual(s["chat_defaults"]["depth"], "normal")
        s = settings.save_settings(self.ud, {"chat_defaults": {"innocence": False, "persona_id": P}})
        self.assertEqual((s["chat_defaults"]["length"], s["chat_defaults"]["innocence"]), ("short", False))
        self.assertEqual(settings.load_settings(self.ud)["slash_commands"],
                         {"/night": "(the next scene should be at night)"})
        with open(os.path.join(self.ud, "settings.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["schema_version"], 1)
        before = snapshot(self.ud)
        bad = [{"slash_commands": {"/regen": "x"}}, {"slash_commands": {"/Night": "x"}},
               {"slash_commands": {"night": "x"}}, {"slash_commands": {"/" + "a" * 22: "x"}},
               {"slash_commands": {"/ok": "x" * 501}}, {"slash_commands": {"/ok": ""}},
               {"slash_commands": ["/ok"]}, {"chat_defaults": {"length": "huge"}},
               {"chat_defaults": {"innocence": "no"}}, {"chat_defaults": {"persona_id": "../x"}},
               {"chat_defaults": {"unknown": 1}}, {"show_speaker_images": "yes"}, {"whatever": 1}]
        for b in bad:
            with self.assertRaises(settings.SettingsError, msg=b):
                settings.save_settings(self.ud, b)
        self.assertEqual(snapshot(self.ud), before)
        for name in settings.BUILTIN_COMMANDS:
            self.assertRegex(name, settings.SLASH_RE)
        settings.save_settings(self.ud, {"slash_commands": {"/a": "y" * 500, "/rain-2": "(rain)"}})
        settings.save_settings(self.ud, {"slash_commands": {}})
        self.assertEqual(settings.load_settings(self.ud)["slash_commands"], {})

    def test_save_cannot_set_adult_confirmed(self):
        s = settings.save_settings(self.ud, {"adult_confirmed": True, "adult_confirmed_at": "2020-01-01",
                                             "auto_progress": True})
        self.assertFalse(s["adult_confirmed"])
        self.assertIsNone(s["adult_confirmed_at"])
        self.assertTrue(s["auto_progress"])
        self.assertFalse(settings.load_settings(self.ud)["adult_confirmed"])
        on = settings.set_adult_confirmed(self.ud, True)
        s = settings.save_settings(self.ud, {"adult_confirmed": False, "adult_confirmed_at": None})
        self.assertTrue(s["adult_confirmed"])                                # kept: only admin can change it
        self.assertEqual(s["adult_confirmed_at"], on["adult_confirmed_at"])
        settings.set_adult_confirmed(self.ud, False)
        self.assertFalse(settings.load_settings(self.ud)["adult_confirmed"])
        with self.assertRaises(settings.SettingsError):
            settings.set_adult_confirmed(self.ud, "yes")

    def test_bad_file_falls_back_to_defaults(self):
        with open(os.path.join(self.ud, "settings.json"), "w", encoding="utf-8") as f:
            json.dump({"adult_confirmed": "true", "slash_commands": {"/regen": "x"},
                       "chat_defaults": {"length": "huge", "depth": "rich"}, "auto_progress": 1}, f)
        s = settings.load_settings(self.ud)
        self.assertFalse(s["adult_confirmed"])                               # only real true counts
        self.assertEqual(s["slash_commands"], {})
        self.assertEqual((s["chat_defaults"]["length"], s["chat_defaults"]["depth"]), ("normal", "rich"))
        self.assertFalse(s["auto_progress"])
        with open(os.path.join(self.ud, "settings.json"), "w") as f:
            f.write("{broken")
        self.assertEqual(settings.load_settings(self.ud), settings.DEFAULTS)

    def test_admin_confirm_revoke_status(self):
        def run(args, typed=""):
            out = io.StringIO()
            code = admin.main(["--userdata", self.ud, "adult"] + args, stdin=io.StringIO(typed), out=out)
            return code, out.getvalue()
        code, text = run(["--status"])
        self.assertIn("not confirmed", text)
        for wrong in ("", "yes\n", "i confirm that i am 18 or over\n", "I confirm that I am 17 or over\n"):
            code, text = run(["--confirm"], wrong)
            self.assertEqual(code, 1)
            self.assertFalse(settings.load_settings(self.ud)["adult_confirmed"])
        self.assertIn("not real age verification", text)
        code, text = run(["--confirm"], "I confirm that I am 18 or over\n")
        self.assertEqual(code, 0)
        s = settings.load_settings(self.ud)
        self.assertTrue(s["adult_confirmed"])
        self.assertRegex(s["adult_confirmed_at"], r"^\d{4}-\d\d-\d\dT")
        self.assertIn("confirmed", run(["--status"])[1])
        run(["--revoke"])
        self.assertFalse(settings.load_settings(self.ud)["adult_confirmed"])
        self.assertIn("self-declaration", admin.__doc__.lower())


# ====================================================================== CLI
class TestCli(Base):
    def run_cli(self, *args, typed=""):
        out = io.StringIO()
        code = cli.main(["--userdata", self.ud] + list(args), stdin=io.StringIO(typed), out=out, catalog=self.cat)
        return code, out.getvalue()

    def test_cli_flow(self):
        code, text = self.run_cli("character", "new", "name=Baek Ryu")
        self.assertEqual(code, 0)
        c = text.strip()
        self.assertRegex(c, r"^chr_[0-9a-f]{12}$")
        code, text = self.run_cli("character", "ready", c)
        self.assertEqual(code, 1)
        self.assertIn("missing age", text)
        self.assertEqual(self.run_cli("character", "set", c, "age", "31")[0], 0)
        self.assertEqual(self.run_cli("character", "set", c, "tags", '["Sword", "Mentor"]')[0], 0)
        self.assertEqual(self.run_cli("character", "set", c, "greeting", "Hello there")[0], 0)
        self.assertEqual(self.run_cli("character", "ready", c)[0], 0)
        d = self.cat.get("character", c)
        self.assertEqual((d["age"], d["tags"], d["greeting"], d["status"]), (31, ["Sword", "Mentor"],
                                                                             "Hello there", "ready"))
        p = self.write_pic(pic())
        code, text = self.run_cli("character", "picture", "add", c, p, "--slot", "avatar")
        self.assertEqual(code, 0, text)
        self.assertRegex(text.strip(), IMG_RE)
        self.assertIn(c, self.run_cli("character", "list")[1])
        self.assertIn(c, self.run_cli("character", "search", "ryu")[1])
        zp = os.path.join(self.tmp, "ryu.zip")
        self.assertEqual(self.run_cli("character", "export", c, zp)[0], 0)
        code, text = self.run_cli("character", "import", zp)
        self.assertEqual(json.loads(text)["status"], "ready")
        code, text = self.run_cli("character", "delete", c, typed="n\n")
        self.assertIn("Nothing deleted", text)
        self.assertTrue(os.path.isdir(self.cat.dir("character", c)))
        self.assertEqual(self.run_cli("--yes", "character", "delete", c)[0], 0)
        self.assertFalse(os.path.isdir(self.cat.dir("character", c)))

    def test_cli_delete_in_use_offers_archive(self):
        self.chats[("story", "sty_namgung1")] = [1]
        code, text = self.run_cli("--yes", "story", "delete", "sty_namgung1", typed="y\n")
        self.assertEqual(code, 1)
        self.assertIn("Archive instead", text)
        self.assertTrue(self.cat.get("story", "sty_namgung1")["archived"])
        self.chats[("persona", P)] = [1]
        code, text = self.run_cli("--yes", "persona", "delete", P, typed="\n")
        self.assertIn("Nothing changed", text)
        self.assertFalse(self.cat.get("persona", P)["archived"])

    def test_cli_lore_and_flagged(self):
        code, text = self.run_cli("--story", "sty_namgung1", "lore", "new", "title=Well", 'keywords=["well"]')
        self.assertEqual(code, 0, text)
        self.assertIn(text.strip(), self.run_cli("--story", "sty_namgung1", "lore", "list")[1])
        self.ready_char("Lia Moon", "Lia", appearance="looks like a child")
        self.assertIn("looks like a child", self.run_cli("character", "flagged")[1])
        self.assertEqual(self.run_cli("character", "fly")[0], 2)


if __name__ == "__main__":
    unittest.main()
