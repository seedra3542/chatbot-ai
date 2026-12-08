"""Phase 5 API: titles, lore, pictures with thumbnails, library lists, search, recent searches, favorites,
import/export (API.md "Titles", "Pictures", "Library"). Owner: LIBRARY.

Real HTTP requests to a server on a free 127.0.0.1 port, a temporary copy of the fixture userdata and a fake model.
No llama-server, no GPU."""
import io
import json
import os
import re
import sys
import time
import unittest
import urllib.parse
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from api_helpers import ApiHarness, PERSONA, STORY_CHARACTER, STORY_STORY  # noqa: E402
from PIL import Image, PngImagePlugin  # noqa: E402
from server.library import images as imgs  # noqa: E402
from server.library import prefs, thumbs  # noqa: E402

PIC_URL = re.compile(r"^/v1/pictures/(character|persona|story)/[a-z]{3}_[a-z0-9]+/img_[0-9a-f]{12}\.png\?size="
                     r"(thumb|medium|full)&exp=\d+&sig=[0-9a-f]{64}$")


def pic(size=(40, 30), mode="RGB", fmt="PNG", color=(200, 30, 30), **kw):
    b = io.BytesIO()
    Image.new(mode, size, color).save(b, format=fmt, **kw)
    return b.getvalue()


CTYPE = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}


class LibraryApiBase(unittest.TestCase):
    harness_kw = {}

    def setUp(self):
        self.h = ApiHarness(start_worker=False, **self.harness_kw)

    def tearDown(self):
        self.h.close()

    # helpers
    def req(self, method, path, json_body=None, **kw):
        return self.h.request(method, path, json_body=json_body, **kw)

    def ok(self, method, path, json_body=None, status=200, **kw):
        r = self.req(method, path, json_body, **kw)
        self.assertEqual(r.status, status, f"{method} {path} -> {r.status} {r.json or r.body[:200]!r}")
        return r

    def upload(self, plural, i, data, ctype="image/png", slot=None, status=201):
        q = f"?slot={urllib.parse.quote(slot)}" if slot else ""
        return self.ok("POST", f"/v1/{plural}/{i}/pictures{q}", body=data, headers={"Content-Type": ctype},
                       status=status)

    def fetch(self, url, auth=False, status=200, headers=None):
        r = self.req("GET", url, auth=auth, headers=headers)
        self.assertEqual(r.status, status, f"GET {url} -> {r.status} {r.json}")
        return r

    def new_character(self, **fields):
        body = {"name": "Baek Ryeon", "short_name": "Ryeon", "age": 30, "status": "ready", **fields}
        return self.ok("POST", "/v1/characters", body, status=201).json["item"]

    def assert_no_adult(self, r):
        raw = r.body.decode("utf-8", "replace")
        self.assertNotIn("adult_confirmed", raw)
        self.assertNotIn("content_level", raw)


# ---------------------------------------------------------------------- titles
class TitleTests(LibraryApiBase):
    def test_list_shapes_filters_and_paging(self):
        r = self.ok("GET", "/v1/titles")
        items = r.json["items"]
        self.assertIsNone(r.json["next_cursor"])
        ids = {i["id"] for i in items}
        self.assertTrue({STORY_STORY, STORY_CHARACTER, PERSONA, "chr_jinyun01"} <= ids)
        for it in items:
            self.assertEqual(set(it), {"kind", "id", "name", "short_name", "mode", "status", "archived", "tags",
                                       "short_description", "missing", "picture", "favorite", "created", "updated"})
        modes = {i["id"]: i["mode"] for i in items}
        self.assertEqual(modes[STORY_CHARACTER], "character")
        self.assertEqual(modes[STORY_STORY], "story")
        self.assertIsNone(modes[PERSONA])
        # kind / mode filters
        r = self.ok("GET", "/v1/titles?kind=story&mode=character")
        self.assertEqual([i["id"] for i in r.json["items"]], [STORY_CHARACTER])
        r = self.ok("GET", "/v1/titles?kind=persona&status=ready")
        self.assertEqual([i["id"] for i in r.json["items"]], [PERSONA])
        # paging: 8 titles, pages of 3
        seen, cursor, pages = [], None, 0
        while True:
            url = "/v1/titles?limit=3&sort=name" + (f"&cursor={cursor}" if cursor else "")
            r = self.ok("GET", url)
            seen += [i["id"] for i in r.json["items"]]
            pages += 1
            cursor = r.json["next_cursor"]
            if not cursor:
                break
        self.assertEqual(len(seen), len(items))
        self.assertEqual(len(set(seen)), len(seen))
        self.assertEqual(pages, -(-len(items) // 3))
        # bad values
        self.assertEqual(self.req("GET", "/v1/titles?kind=lore").json["error"]["code"], "invalid_field")
        self.assertEqual(self.req("GET", "/v1/titles?limit=500").status, 400)
        self.assertEqual(self.req("GET", "/v1/titles?cursor=@@@").json["error"]["code"], "bad_cursor")
        self.assertEqual(self.req("GET", "/v1/titles", auth=False).status, 401)

    def test_sort_by_updated_newest_first(self):
        a = self.new_character(name="Aaa One", short_name="Aaa")
        time.sleep(1.1)                                     # definition times have whole seconds
        b = self.new_character(name="Bbb Two", short_name="Bbb")
        ids = [i["id"] for i in self.ok("GET", "/v1/titles?kind=character").json["items"]]
        self.assertLess(ids.index(b["id"]), ids.index(a["id"]))
        names = [i["name"] for i in self.ok("GET", "/v1/titles?kind=character&sort=name").json["items"]]
        self.assertEqual(names, sorted(names, key=str.lower))

    def test_character_crud(self):
        c = self.new_character(tags=["Sword", "Mentor"])
        self.assertTrue(c["id"].startswith("chr_"))
        self.assertEqual((c["kind"], c["status"], c["missing"], c["favorite"]), ("character", "ready", [], False))
        self.assertEqual(c["in_use"], {"chats": [], "stories": []})
        self.assertEqual(set(c["pictures"]), {"avatar", "expressions", "gallery", "cover"})
        self.assertRegex(c["created"], r"[+-]\d\d:\d\d$")
        r = self.ok("PATCH", f"/v1/characters/{c['id']}", {"rank": "Peak", "tags": ["Sword"]})
        self.assertEqual((r.json["item"]["rank"], r.json["item"]["tags"]), ("Peak", ["Sword"]))
        self.assertEqual(self.ok("GET", f"/v1/characters/{c['id']}").json["item"]["rank"], "Peak")
        # a wrong field changes nothing
        r = self.req("PATCH", f"/v1/characters/{c['id']}", {"rank": "X", "age": "old"})
        self.assertEqual((r.status, r.json["error"]["code"]), (400, "invalid_definition"))
        self.assertEqual(self.ok("GET", f"/v1/characters/{c['id']}").json["item"]["rank"], "Peak")
        r = self.req("PATCH", f"/v1/characters/{c['id']}", {"id": "chr_other1"})
        self.assertEqual((r.status, r.json["error"]["code"]), (400, "unknown_field"))
        r = self.req("PATCH", f"/v1/characters/{c['id']}", {"images": {}})
        self.assertEqual(r.json["error"]["code"], "unknown_field")
        # delete needs confirmation
        r = self.req("DELETE", f"/v1/characters/{c['id']}")
        self.assertEqual((r.status, r.json["error"]["code"]), (409, "needs_confirmation"))
        self.assertIn("message", r.json["error"]["details"])
        self.ok("DELETE", f"/v1/characters/{c['id']}?confirm=true", status=204)
        self.assertEqual(self.req("GET", f"/v1/characters/{c['id']}").status, 404)

    def test_wrong_prefix_and_unknown_ids_are_404(self):
        self.assertEqual(self.req("GET", f"/v1/characters/{STORY_STORY}").status, 404)
        self.assertEqual(self.req("GET", "/v1/stories/sty_nothere1").status, 404)
        self.assertEqual(self.req("GET", "/v1/personas/ply_nothere1").status, 404)
        self.assertEqual(self.req("DELETE", "/v1/personas/ply_nothere1?confirm=true").status, 404)

    def test_persona_and_story_crud(self):
        p = self.ok("POST", "/v1/personas", {"name": "Seol", "age": 25, "status": "ready"}, status=201).json["item"]
        self.assertEqual((p["kind"], p["status"]), ("persona", "ready"))
        p2 = self.ok("POST", f"/v1/personas/{p['id']}/duplicate", status=201).json["item"]
        self.assertEqual(p2["name"], "Seol copy")
        c = self.new_character()
        s = self.ok("POST", "/v1/stories", {"title": "Night Market", "mode": "character", "character_ids": [c["id"]],
                                            "tags": ["Mystery"], "status": "ready",
                                            "starting_scenarios": [{"id": "gate", "name": "At the gate",
                                                                    "text": "**Lanterns sway.**"}]},
                    status=201).json["item"]
        self.assertEqual((s["mode"], s["status"], s["lore_count"]), ("character", "ready", 0))
        self.assertEqual([x["id"] for x in s["characters"]], [c["id"]])
        self.assertEqual([x["id"] for x in s["starting_scenarios"]], ["default", "gate"])
        # the character is now used by a story
        self.assertEqual(self.ok("GET", f"/v1/characters/{c['id']}").json["item"]["in_use"]["stories"], [s["id"]])
        r = self.req("DELETE", f"/v1/characters/{c['id']}?confirm=true")
        self.assertEqual((r.status, r.json["error"]["code"]), (409, "in_use"))
        self.assertEqual(r.json["error"]["details"]["stories"], [s["id"]])
        # a character-mode story with two characters is refused
        c2 = self.new_character(name="Second One", short_name="Second")
        r = self.req("PATCH", f"/v1/stories/{s['id']}", {"character_ids": [c["id"], c2["id"]]})
        self.assertEqual(r.json["error"]["code"], "invalid_definition")
        self.ok("DELETE", f"/v1/stories/{s['id']}?confirm=true", status=204)
        self.ok("DELETE", f"/v1/characters/{c['id']}?confirm=true", status=204)

    def test_drafts_and_missing_fields(self):
        # status ready with a missing field: saved as a draft (API.md), listing what is missing
        r = self.ok("POST", "/v1/characters", {"name": "No Age", "short_name": "Noage", "status": "ready"},
                    status=201)
        c = r.json["item"]
        self.assertEqual(c["status"], "draft")
        self.assertIn("age", c["missing"])
        drafts = self.ok("GET", "/v1/titles?status=draft").json["items"]
        self.assertEqual([d["id"] for d in drafts], [c["id"]])
        self.assertIn("age", drafts[0]["missing"])
        r = self.req("PUT", f"/v1/characters/{c['id']}/status", {"status": "ready"})
        self.assertEqual((r.status, r.json["error"]["code"]), (422, "missing_fields"))
        self.assertIn("age", r.json["error"]["details"]["missing"])
        self.ok("PATCH", f"/v1/characters/{c['id']}", {"age": 40})
        r = self.ok("PUT", f"/v1/characters/{c['id']}/status", {"status": "ready"})
        self.assertEqual((r.json["item"]["status"], r.json["item"]["missing"]), ("ready", []))
        r = self.ok("PUT", f"/v1/characters/{c['id']}/status", {"status": "draft"})
        self.assertEqual(r.json["item"]["status"], "draft")
        self.assertEqual(self.req("PUT", f"/v1/characters/{c['id']}/status", {"status": "x"}).status, 400)
        self.assertEqual(self.req("PUT", f"/v1/characters/{c['id']}/status", {}).status, 400)
        # an empty draft
        d = self.ok("POST", "/v1/personas", {}, status=201).json["item"]
        self.assertEqual(d["status"], "draft")
        self.assertTrue({"name", "age"} <= set(d["missing"]))

    def test_duplicate_archive_restore(self):
        src = self.ok("GET", f"/v1/stories/{STORY_STORY}").json["item"]
        dup = self.ok("POST", f"/v1/stories/{STORY_STORY}/duplicate", status=201).json["item"]
        self.assertNotEqual(dup["id"], STORY_STORY)
        self.assertEqual(dup["title"], src["title"] + " (copy)")
        self.assertEqual(dup["lore_count"], src["lore_count"])
        r = self.ok("POST", f"/v1/stories/{dup['id']}/archive")
        self.assertTrue(r.json["item"]["archived"])
        ids = [i["id"] for i in self.ok("GET", "/v1/titles?kind=story").json["items"]]
        self.assertNotIn(dup["id"], ids)
        ids = [i["id"] for i in self.ok("GET", "/v1/titles?kind=story&archived=only").json["items"]]
        self.assertEqual(ids, [dup["id"]])
        ids = [i["id"] for i in self.ok("GET", "/v1/titles?kind=story&archived=true").json["items"]]
        self.assertIn(dup["id"], ids)
        self.assertIn(STORY_STORY, ids)
        r = self.ok("POST", f"/v1/stories/{dup['id']}/restore")
        self.assertFalse(r.json["item"]["archived"])

    def test_delete_in_use_by_chat(self):
        chat_id = self.h.api.store.create_chat(STORY_STORY, PERSONA)
        st = self.ok("GET", f"/v1/stories/{STORY_STORY}").json["item"]
        self.assertEqual(st["in_use"]["chats"], [chat_id])
        r = self.req("DELETE", f"/v1/stories/{STORY_STORY}?confirm=true")
        self.assertEqual((r.status, r.json["error"]["code"]), (409, "in_use"))
        self.assertEqual(r.json["error"]["details"]["chats"], [chat_id])
        r = self.req("DELETE", f"/v1/personas/{PERSONA}?confirm=true")
        self.assertEqual(r.json["error"]["code"], "in_use")
        self.ok("GET", f"/v1/stories/{STORY_STORY}")          # still there

    def test_childlike_flags_and_review(self):
        c = self.new_character(full_description="She has a childlike body and a small child's voice.")
        self.assertTrue(c["childlike_flags"])
        items = self.ok("GET", "/v1/library/review").json["items"]
        hit = [i for i in items if i["id"] == c["id"]]
        self.assertEqual(len(hit), 1)
        self.assertEqual(set(hit[0]), {"kind", "id", "story_id", "name", "phrases", "age"})
        self.assertEqual((hit[0]["kind"], hit[0]["age"]), ("character", 30))

    def test_no_adult_flag_anywhere(self):
        for path in ("/v1/titles", f"/v1/stories/{STORY_MINOR_ID}", f"/v1/personas/{PERSONA}",
                     "/v1/library/recent", "/v1/library/favorites", "/v1/library/tags", "/v1/library/review"):
            self.assert_no_adult(self.ok("GET", path))
        r = self.req("PATCH", f"/v1/personas/{PERSONA}", {"adult_confirmed": True})
        self.assertEqual(r.json["error"]["code"], "unknown_field")


STORY_MINOR_ID = "sty_minor001"


# ---------------------------------------------------------------------- lore
class LoreTests(LibraryApiBase):
    def test_lore_crud(self):
        base = f"/v1/stories/{STORY_STORY}/lore"
        items = self.ok("GET", base).json["items"]
        n0 = len(items)
        self.assertTrue(n0 >= 1)
        self.assertEqual(set(items[0]), {"id", "story_id", "title", "keywords", "text", "always_on", "known_by",
                                         "enabled", "archived"})
        e = self.ok("POST", base, {"title": "The Well", "keywords": ["well"], "text": "An old well.",
                                   "known_by": ["chr_jinyun01"]}, status=201).json["item"]
        self.assertTrue(e["id"].startswith("lor_"))
        self.assertEqual((e["story_id"], e["known_by"]), (STORY_STORY, ["chr_jinyun01"]))
        self.assertEqual(self.ok("GET", f"{base}/{e['id']}").json["item"]["title"], "The Well")
        r = self.ok("PATCH", f"{base}/{e['id']}", {"text": "A dry well.", "always_on": True})
        self.assertEqual((r.json["item"]["text"], r.json["item"]["always_on"]), ("A dry well.", True))
        self.assertEqual(self.req("PATCH", f"{base}/{e['id']}", {"story_id": "x"}).json["error"]["code"],
                         "unknown_field")
        self.assertEqual(self.req("PATCH", f"{base}/{e['id']}", {"known_by": ["nobody"]}).status, 400)
        d = self.ok("POST", f"{base}/{e['id']}/duplicate", status=201).json["item"]
        self.assertEqual(d["title"], "The Well (copy)")
        self.assertTrue(self.ok("POST", f"{base}/{e['id']}/archive").json["item"]["archived"])
        ids = [x["id"] for x in self.ok("GET", base).json["items"]]
        self.assertNotIn(e["id"], ids)
        self.assertEqual([x["id"] for x in self.ok("GET", base + "?archived=only").json["items"]], [e["id"]])
        self.assertFalse(self.ok("POST", f"{base}/{e['id']}/restore").json["item"]["archived"])
        self.assertEqual(self.req("DELETE", f"{base}/{e['id']}").json["error"]["code"], "needs_confirmation")
        self.ok("DELETE", f"{base}/{e['id']}?confirm=true", status=204)
        self.assertEqual(self.req("GET", f"{base}/{e['id']}").status, 404)
        self.assertEqual(len(self.ok("GET", base).json["items"]), n0 + 1)        # the duplicate stays
        # the story's lore_count follows
        self.assertEqual(self.ok("GET", f"/v1/stories/{STORY_STORY}").json["item"]["lore_count"], n0 + 1)

    def test_lore_of_another_story_is_404(self):
        lid = self.ok("GET", f"/v1/stories/{STORY_STORY}/lore").json["items"][0]["id"]
        self.assertEqual(self.req("GET", f"/v1/stories/{STORY_CHARACTER}/lore/{lid}").status, 404)
        self.assertEqual(self.req("GET", "/v1/stories/sty_nothere1/lore").status, 404)


# ---------------------------------------------------------------------- import / export
class ImportExportTests(LibraryApiBase):
    def test_story_zip_round_trip_with_characters_and_pictures(self):
        self.upload("stories", STORY_STORY, pic(fmt="PNG"))
        r = self.ok("GET", f"/v1/stories/{STORY_STORY}/export?with_characters=true")
        self.assertEqual(r.headers["Content-Type"], "application/zip")
        self.assertIn(f'filename="{STORY_STORY}.zip"', r.headers["Content-Disposition"])
        names = zipfile.ZipFile(io.BytesIO(r.body)).namelist()
        self.assertIn("story.json", names)
        self.assertIn("lorebook.json", names)
        self.assertTrue(any(n.startswith("characters/chr_jinyun01/") for n in names))
        self.assertTrue(any(n.startswith("images/img_") for n in names))
        r = self.ok("POST", "/v1/import", body=r.body, headers={"Content-Type": "application/zip"}, status=201)
        res = r.json["result"]
        self.assertEqual(res["kind"], "story")
        self.assertNotEqual(res["id"], STORY_STORY)
        self.assertEqual(len(res["characters"]), 3)
        new = self.ok("GET", f"/v1/stories/{res['id']}").json["item"]
        old = self.ok("GET", f"/v1/stories/{STORY_STORY}").json["item"]
        self.assertEqual(new["title"], old["title"])
        self.assertEqual(new["lore_count"], old["lore_count"])
        self.assertEqual(sorted(new["character_ids"]), sorted(res["characters"]))
        self.assertIsNotNone(new["pictures"]["cover"])
        self.fetch(new["pictures"]["cover"]["full"])
        # no temp files left in the system temp folder by us
        self.assertFalse([f for f in os.listdir(os.environ.get("TEMP", "/tmp")) if f.startswith("mimir_import_")
                          and f.endswith(".zip") and time.time() - os.path.getmtime(
                              os.path.join(os.environ.get("TEMP", "/tmp"), f)) < 30])

    def test_character_json_round_trip_and_bare_json_import(self):
        r = self.ok("GET", "/v1/characters/chr_jinyun01/export?format=json")
        self.assertEqual(r.headers["Content-Type"], "application/json")
        card = json.loads(r.body)
        self.assertEqual(card["id"], "chr_jinyun01")
        r = self.ok("POST", "/v1/import?kind=character", body=r.body, headers={"Content-Type": "application/json"},
                    status=201)
        self.assertEqual(r.json["result"]["kind"], "character")
        self.assertEqual(self.ok("GET", f"/v1/characters/{r.json['result']['id']}").json["item"]["name"],
                         card["name"])
        # wrong kind asked for: refused, nothing written
        before = len(self.ok("GET", "/v1/titles?kind=character").json["items"])
        r = self.req("POST", "/v1/import?kind=persona", body=json.dumps(card).encode(),
                     headers={"Content-Type": "application/json"})
        self.assertEqual((r.status, r.json["error"]["code"]), (422, "import_rejected"))
        self.assertEqual(len(self.ok("GET", "/v1/titles?kind=character").json["items"]), before)
        self.assertEqual(self.req("GET", "/v1/characters/chr_jinyun01/export?with_characters=true").status, 400)

    def test_lore_import_into_story(self):
        body = json.dumps({"schema_version": 2, "entries": [{"title": "Gate", "keywords": ["gate"],
                                                            "text": "The north gate."}]}).encode()
        r = self.req("POST", "/v1/import?kind=lore", body=body, headers={"Content-Type": "application/json"})
        self.assertEqual(r.json["error"]["code"], "invalid_field")
        r = self.ok("POST", f"/v1/import?kind=lore&story_id={STORY_CHARACTER}", body=body,
                    headers={"Content-Type": "application/json"}, status=201)
        lid = r.json["result"]["lore"][0]
        self.assertEqual(self.ok("GET", f"/v1/stories/{STORY_CHARACTER}/lore/{lid}").json["item"]["title"], "Gate")

    def test_import_refusals(self):
        r = self.req("POST", "/v1/import", body=b"x", headers={"Content-Type": "text/plain"})
        self.assertEqual((r.status, r.json["error"]["code"]), (415, "unsupported_media_type"))
        r = self.req("POST", "/v1/import", body=b"PK\x03\x04garbage", headers={"Content-Type": "application/zip"})
        self.assertEqual((r.status, r.json["error"]["code"]), (422, "import_rejected"))
        r = self.req("POST", "/v1/import", body=b"{not json", headers={"Content-Type": "application/json"})
        self.assertEqual(r.json["error"]["code"], "import_rejected")


class ImportLimitTests(LibraryApiBase):
    harness_kw = {"api": {"max_import_bytes": 1000}}

    def test_import_too_large(self):
        r = self.req("POST", "/v1/import", body=b"{" + b" " * 2000 + b"}", headers={"Content-Type": "application/json"})
        self.assertEqual((r.status, r.json["error"]["code"]), (413, "payload_too_large"))


# ---------------------------------------------------------------------- pictures
class PictureTests(LibraryApiBase):
    def test_upload_each_type_and_fetch_every_size(self):
        c = self.new_character()
        for fmt, slot in (("PNG", "avatar"), ("JPEG", "expression:happy"), ("WEBP", "gallery")):
            r = self.upload("characters", c["id"], pic(fmt=fmt, size=(1000, 500)), CTYPE[fmt], slot)
            ref = r.json["picture"]
            self.assertRegex(ref["name"], r"^img_[0-9a-f]{12}\.png$")
            for size in ("thumb", "medium", "full"):
                self.assertRegex(ref[size], PIC_URL)
            item = r.json["item"]
            if slot == "avatar":
                self.assertEqual(item["pictures"]["avatar"]["name"], ref["name"])
            elif slot == "gallery":
                self.assertEqual([g["name"] for g in item["pictures"]["gallery"]], [ref["name"]])
            else:
                self.assertEqual(item["pictures"]["expressions"]["happy"]["name"], ref["name"])
            full = self.fetch(ref["full"])
            self.assertEqual(full.headers["Content-Type"], "image/png")
            self.assertEqual(full.headers["Cache-Control"], "private, max-age=86400")
            self.assertEqual(Image.open(io.BytesIO(full.body)).size, (1000, 500))
            th = self.fetch(ref["thumb"])
            self.assertEqual(th.headers["Content-Type"], "image/webp")
            self.assertEqual(Image.open(io.BytesIO(th.body)).format, "WEBP")
            self.assertEqual(Image.open(io.BytesIO(th.body)).size, (256, 128))
            md = self.fetch(ref["medium"])
            self.assertEqual(Image.open(io.BytesIO(md.body)).size, (768, 384))
            self.assertNotEqual(th.headers["ETag"], md.headers["ETag"])
            cached = os.path.join(self.h.userdata, "cache", "thumbs", c["id"], ref["name"][:-4] + "_256.webp")
            self.assertTrue(os.path.isfile(cached))
            # the same picture again comes from the cache, byte for byte
            self.assertEqual(self.fetch(ref["thumb"]).body, th.body)
        # summary picture is the avatar
        s = [i for i in self.ok("GET", "/v1/titles?kind=character").json["items"] if i["id"] == c["id"]][0]
        self.assertIsNotNone(s["picture"])

    def test_small_picture_is_not_scaled_up(self):
        c = self.new_character()
        ref = self.upload("characters", c["id"], pic(size=(100, 60)), slot="avatar").json["picture"]
        self.assertEqual(Image.open(io.BytesIO(self.fetch(ref["thumb"]).body)).size, (100, 60))

    def test_etag_gives_304(self):
        c = self.new_character()
        ref = self.upload("characters", c["id"], pic()).json["picture"]
        r = self.fetch(ref["thumb"])
        r2 = self.fetch(ref["thumb"], status=304, headers={"If-None-Match": r.headers["ETag"]})
        self.assertEqual(r2.body, b"")

    def test_resize_to_2048(self):
        c = self.new_character()
        ref = self.upload("characters", c["id"], pic(size=(3000, 1000), mode="L", color=90)).json["picture"]
        full = Image.open(io.BytesIO(self.fetch(ref["full"]).body))
        self.assertEqual(full.size, (2048, 683))
        ref = self.upload("characters", c["id"], pic(size=(1200, 4000), mode="L", color=90),
                          slot="gallery").json["picture"]
        self.assertEqual(Image.open(io.BytesIO(self.fetch(ref["full"]).body)).size, (614, 2048))
        # exactly at the limit: untouched
        ref = self.upload("characters", c["id"], pic(size=(2048, 10), mode="L", color=90),
                          slot="gallery").json["picture"]
        self.assertEqual(Image.open(io.BytesIO(self.fetch(ref["full"]).body)).size, (2048, 10))

    def test_imports_are_resized_too(self):
        big = pic(size=(2600, 1300), mode="L", color=50)
        card = {"schema_version": 2, "id": "chr_big00001", "name": "Big Pic", "short_name": "Big", "age": 33,
                "images": {"avatar": "a.png"}}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("character.json", json.dumps(card))
            z.writestr("images/a.png", big)
        r = self.ok("POST", "/v1/import", body=buf.getvalue(), headers={"Content-Type": "application/zip"},
                    status=201)
        item = self.ok("GET", f"/v1/characters/{r.json['result']['id']}").json["item"]
        full = self.fetch(item["pictures"]["avatar"]["full"])
        self.assertEqual(Image.open(io.BytesIO(full.body)).size, (2048, 1024))

    def test_metadata_is_stripped(self):
        c = self.new_character()
        exif = Image.Exif()
        exif[0x010E] = "SECRET-DESCRIPTION"
        exif[0x013B] = "SECRET-ARTIST"
        jpg = pic(fmt="JPEG", exif=exif.tobytes())
        self.assertIn(b"SECRET-ARTIST", jpg)
        ref = self.upload("characters", c["id"], jpg, "image/jpeg").json["picture"]
        full = self.fetch(ref["full"]).body
        self.assertNotIn(b"SECRET", full)
        self.assertNotIn("exif", Image.open(io.BytesIO(full)).info)
        info = PngImagePlugin.PngInfo()
        info.add_text("Comment", "SECRET-TEXT")
        png = pic(fmt="PNG", pnginfo=info)
        self.assertIn(b"SECRET-TEXT", png)
        ref = self.upload("characters", c["id"], png, slot="gallery").json["picture"]
        for size in ("full", "thumb", "medium"):
            self.assertNotIn(b"SECRET", self.fetch(ref[size]).body)
        # the stored file on disk too
        p = os.path.join(self.h.userdata, "characters", c["id"], "images", ref["name"])
        with open(p, "rb") as f:
            self.assertNotIn(b"SECRET", f.read())

    def test_refusals(self):
        c = self.new_character()
        base = f"/v1/characters/{c['id']}/pictures"
        r = self.req("POST", base, body=b"just text", headers={"Content-Type": "image/png"})
        self.assertEqual((r.status, r.json["error"]["code"]), (422, "bad_image"))
        r = self.req("POST", base, body=pic(fmt="GIF", mode="P", color=1), headers={"Content-Type": "image/png"})
        self.assertEqual((r.status, r.json["error"]["code"]), (422, "bad_image"))
        r = self.req("POST", base, body=pic(), headers={"Content-Type": "image/gif"})
        self.assertEqual((r.status, r.json["error"]["code"]), (415, "unsupported_media_type"))
        r = self.req("POST", base, body=pic(), headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(r.status, 415)
        r = self.req("POST", base + "?slot=cover", body=pic(), headers={"Content-Type": "image/png"})
        self.assertEqual((r.status, r.json["error"]["code"]), (400, "invalid_field"))
        r = self.req("POST", "/v1/characters/chr_nothere1/pictures", body=pic(), headers={"Content-Type": "image/png"})
        self.assertEqual(r.status, 404)
        r = self.req("POST", base, body=pic(size=(4097, 8), mode="L", color=0), headers={"Content-Type": "image/png"})
        self.assertEqual(r.json["error"]["code"], "bad_image")
        # nothing was saved by any refusal
        idir = os.path.join(self.h.userdata, "characters", c["id"], "images")
        self.assertFalse(os.path.isdir(idir) and os.listdir(idir))

    def test_use_and_remove_picture(self):
        c = self.new_character()
        a = self.upload("characters", c["id"], pic(), slot="gallery").json["picture"]["name"]
        r = self.ok("PUT", f"/v1/characters/{c['id']}/pictures/expression:neutral", {"name": a})
        self.assertEqual(r.json["item"]["pictures"]["expressions"]["neutral"]["name"], a)
        r = self.req("PUT", f"/v1/characters/{c['id']}/pictures/avatar", {"name": "img_000000000000.png"})
        self.assertEqual(r.json["error"]["code"], "bad_image")
        r = self.req("PUT", f"/v1/characters/{c['id']}/pictures/avatar", {"name": "../x"})
        self.assertEqual(r.json["error"]["code"], "invalid_field")
        ref = {"full": self.ok("GET", f"/v1/characters/{c['id']}").json["item"]["pictures"]["gallery"][0]["thumb"]}
        self.fetch(ref["full"])                              # makes a cached thumbnail
        r = self.ok("DELETE", f"/v1/characters/{c['id']}/pictures/gallery?name={a}")
        self.assertEqual(r.json["removed"], [])               # still used as neutral
        self.assertEqual(r.json["item"]["pictures"]["gallery"], [])
        r = self.ok("DELETE", f"/v1/characters/{c['id']}/pictures/expression:neutral")
        self.assertEqual(r.json["removed"], [a])
        self.assertEqual(self.fetch(ref["full"], status=404).json["error"]["code"], "not_found")
        self.assertFalse(os.path.exists(os.path.join(self.h.userdata, "cache", "thumbs", c["id"],
                                                     a[:-4] + "_256.webp")))

    def test_persona_and_story_slots(self):
        r = self.upload("personas", PERSONA, pic(fmt="WEBP"), "image/webp")
        self.assertEqual(r.json["item"]["pictures"]["avatar"]["name"], r.json["picture"]["name"])
        r = self.upload("stories", STORY_STORY, pic(fmt="JPEG"), "image/jpeg")
        self.assertEqual(r.json["item"]["pictures"]["cover"]["name"], r.json["picture"]["name"])
        r = self.req("POST", f"/v1/personas/{PERSONA}/pictures?slot=gallery", body=pic(),
                     headers={"Content-Type": "image/png"})
        self.assertEqual(r.status, 400)

    def test_character_mode_story_uses_character_avatar(self):
        ref = self.upload("characters", "chr_jinyun01", pic()).json["picture"]
        items = {i["id"]: i for i in self.ok("GET", "/v1/titles?kind=story").json["items"]}
        self.assertEqual(items[STORY_CHARACTER]["picture"]["name"], ref["name"])
        self.assertIn("/v1/pictures/character/chr_jinyun01/", items[STORY_CHARACTER]["picture"]["thumb"])
        self.assertIsNone(items[STORY_STORY]["picture"])      # story mode without a cover

    def test_signed_links(self):
        c = self.new_character()
        ref = self.upload("characters", c["id"], pic()).json["picture"]
        path = ref["full"].split("?")[0]
        # no header, no signature: 401
        self.assertEqual(self.fetch(path, status=401).json["error"]["code"], "unauthorized")
        # the token header works without a signature
        self.fetch(path + "?size=thumb", auth=True)
        # an expired signature
        expired = self.h.api.token.sign(path, -5)
        self.fetch(f"{path}?size=full&{expired}", status=401)
        # a signature for another picture
        other = self.h.api.token.sign(path.replace(ref["name"], "img_0123456789ab.png"), 3600)
        self.fetch(f"{path}?size=full&{other}", status=401)
        # a wrong token header is refused even with a good signature
        self.fetch(ref["full"], status=401, headers={"Authorization": "Bearer wrong"})
        # rotating the token invalidates every link
        self.fetch(ref["full"])
        time.sleep(0.02)
        self.h.api.token.rotate()
        self.fetch(ref["full"], status=401)
        # wrong kind / prefix
        self.fetch(path.replace("/character/", "/persona/") + "?size=full", auth=True, status=404)
        self.fetch(f"/v1/pictures/lore/{c['id']}/{ref['name']}", auth=True, status=404)
        self.fetch(path + "?size=huge", auth=True, status=400)

    def test_placeholder(self):
        ref = self.h.api.placeholder_ref()
        for size, px in (("thumb", 256), ("medium", 768)):
            r = self.fetch(ref[size])
            self.assertEqual(r.headers["Content-Type"], "image/png")
            self.assertEqual(Image.open(io.BytesIO(r.body)).size, (px, px))
        self.fetch("/v1/pictures/placeholder?size=thumb", status=401)

    def test_delete_title_drops_cache_and_favorite(self):
        c = self.new_character()
        ref = self.upload("characters", c["id"], pic()).json["picture"]
        self.fetch(ref["thumb"])
        self.ok("PUT", f"/v1/library/favorites/character/{c['id']}")
        self.ok("DELETE", f"/v1/characters/{c['id']}?confirm=true", status=204)
        self.assertFalse(os.path.exists(os.path.join(self.h.userdata, "cache", "thumbs", c["id"])))
        self.assertNotIn(("character", c["id"]), prefs.favorite_keys(self.h.api.db))


class UploadLimitTests(LibraryApiBase):
    harness_kw = {"api": {"max_image_bytes": 2000}}

    def test_oversize_upload(self):
        big = os.urandom(3000)
        r = self.req("POST", "/v1/characters/chr_jinyun01/pictures", body=big, headers={"Content-Type": "image/png"})
        self.assertEqual((r.status, r.json["error"]["code"]), (413, "payload_too_large"))
        self.assertEqual(r.json["error"]["details"]["limit_bytes"], 2000)


# ---------------------------------------------------------------------- library lists
class LibraryListTests(LibraryApiBase):
    def test_recent_played_ordering(self):
        self.assertEqual(self.ok("GET", "/v1/library/recent").json["items"], [])
        db = self.h.api.db
        a = self.h.api.store.create_chat(STORY_STORY, PERSONA)
        b = self.h.api.store.create_chat(STORY_CHARACTER, PERSONA)
        a2 = self.h.api.store.create_chat(STORY_STORY, PERSONA)
        with db.transaction() as cx:
            cx.execute("UPDATE chats SET updated=? WHERE id=?", (1.76e9 + 1000, a))
            cx.execute("UPDATE chats SET updated=? WHERE id=?", (1.76e9 + 3000, b))
            cx.execute("UPDATE chats SET updated=? WHERE id=?", (1.76e9 + 2000, a2))
        items = self.ok("GET", "/v1/library/recent").json["items"]
        self.assertEqual([(i["id"], i["last_chat_id"]) for i in items], [(STORY_CHARACTER, b), (STORY_STORY, a2)])
        self.assertTrue(items[0]["last_played"])
        with db.transaction() as cx:
            cx.execute("UPDATE chats SET updated=? WHERE id=?", (1.76e9 + 5000, a))
        items = self.ok("GET", "/v1/library/recent").json["items"]
        self.assertEqual([(i["id"], i["last_chat_id"]) for i in items], [(STORY_STORY, a), (STORY_CHARACTER, b)])
        items = self.ok("GET", "/v1/library/recent?mode=character").json["items"]
        self.assertEqual([i["id"] for i in items], [STORY_CHARACTER])
        r = self.ok("GET", "/v1/library/recent?limit=1")
        self.assertEqual(len(r.json["items"]), 1)
        self.assertEqual(len(self.ok("GET", f"/v1/library/recent?limit=1&cursor={r.json['next_cursor']}")
                             .json["items"]), 1)
        # an archived story drops out
        self.ok("POST", f"/v1/stories/{STORY_STORY}/archive")
        self.assertEqual([i["id"] for i in self.ok("GET", "/v1/library/recent").json["items"]], [STORY_CHARACTER])

    def test_search_and_recent_searches(self):
        r = self.ok("GET", "/v1/library/search?q=Jinyun")
        items = r.json["items"]
        self.assertEqual(items[0]["id"], "chr_jinyun01")
        self.assertIn("score", items[0])
        self.assertTrue(all(i["kind"] in ("story", "character", "persona") for i in items))
        self.assertEqual([i["kind"] for i in self.ok("GET", "/v1/library/search?q=jinyun&kind=story")
                          .json["items"]], ["story"] * len(self.ok("GET", "/v1/library/search?q=jinyun&kind=story")
                                                            .json["items"]))
        self.assertEqual(self.ok("GET", "/v1/library/search?q=zzqqxx").json["items"], [])
        self.assertEqual(self.req("GET", "/v1/library/search?q=%20%20").json["error"]["code"], "invalid_field")
        self.ok("GET", "/v1/library/search?q=not+recorded&record=false")
        rs = self.ok("GET", "/v1/library/recent-searches").json["items"]
        self.assertEqual([x["query"] for x in rs[:2]], ["zzqqxx", "jinyun"])
        self.assertNotIn("not recorded", [x["query"] for x in rs])
        self.assertEqual(set(rs[0]), {"id", "query", "at"})
        # normalised: spaces collapsed, the same query moves to the top without a duplicate
        self.ok("GET", "/v1/library/search?q=%20%20Jinyun%20%20")
        rs = self.ok("GET", "/v1/library/recent-searches").json["items"]
        self.assertEqual([x["query"] for x in rs], ["Jinyun", "zzqqxx", "jinyun"])
        self.ok("GET", "/v1/library/search?q=" + "a" * 150)
        self.assertEqual(len(self.ok("GET", "/v1/library/recent-searches").json["items"][0]["query"]), 100)
        # delete one, then all
        self.ok("DELETE", f"/v1/library/recent-searches/{rs[0]['id']}", status=204)
        self.assertNotIn("Jinyun", [x["query"] for x in self.ok("GET", "/v1/library/recent-searches")
                                    .json["items"]])
        self.assertEqual(self.req("DELETE", f"/v1/library/recent-searches/{rs[0]['id']}").status, 404)
        self.ok("DELETE", "/v1/library/recent-searches", status=204)
        self.assertEqual(self.ok("GET", "/v1/library/recent-searches").json["items"], [])

    def test_recent_search_cap(self):
        for n in range(25):
            self.ok("GET", f"/v1/library/search?q=word{n}")
        rs = self.ok("GET", "/v1/library/recent-searches").json["items"]
        self.assertEqual(len(rs), 20)
        self.assertEqual(rs[0]["query"], "word24")
        self.assertEqual(rs[-1]["query"], "word5")
        (count,) = self.h.api.db.one("SELECT COUNT(*) FROM recent_searches")
        self.assertEqual(count, 20)

    def test_search_paging_records_once(self):
        r = self.ok("GET", "/v1/library/search?q=a&limit=2")
        self.assertIsNotNone(r.json["next_cursor"])
        self.ok("GET", f"/v1/library/search?q=a&limit=2&cursor={r.json['next_cursor']}")
        self.assertEqual([x["query"] for x in self.ok("GET", "/v1/library/recent-searches").json["items"]], ["a"])

    def test_search_words_never_logged(self):
        self.ok("GET", "/v1/library/search?q=privateword123")
        self.ok("GET", "/v1/titles?tag=secrettag456")
        with open(os.path.join(self.h.userdata, "logs", "api.log"), encoding="utf-8") as f:
            log = f.read()
        self.assertIn("/v1/library/search", log)
        self.assertNotIn("privateword123", log)
        self.assertNotIn("secrettag456", log)

    def test_favorites(self):
        self.assertEqual(self.ok("GET", "/v1/library/favorites").json["items"], [])
        self.assertEqual(self.ok("PUT", f"/v1/library/favorites/story/{STORY_STORY}").json, {"favorite": True})
        self.ok("PUT", f"/v1/library/favorites/story/{STORY_STORY}")              # twice is fine
        time.sleep(0.01)
        self.ok("PUT", "/v1/library/favorites/character/chr_soha0001")
        items = self.ok("GET", "/v1/library/favorites").json["items"]
        self.assertEqual([i["id"] for i in items], ["chr_soha0001", STORY_STORY])
        self.assertTrue(all(i["favorite"] and i["favorited_at"] for i in items))
        self.assertEqual([i["id"] for i in self.ok("GET", "/v1/library/favorites?kind=story").json["items"]],
                         [STORY_STORY])
        self.assertTrue(self.ok("GET", f"/v1/stories/{STORY_STORY}").json["item"]["favorite"])
        fav = {i["id"]: i["favorite"] for i in self.ok("GET", "/v1/titles").json["items"]}
        self.assertTrue(fav[STORY_STORY])
        self.assertFalse(fav[STORY_CHARACTER])
        self.assertEqual(self.req("PUT", "/v1/library/favorites/story/sty_nothere1").status, 404)
        self.assertEqual(self.req("PUT", "/v1/library/favorites/lore/lor_abcd1234").status, 404)
        self.assertEqual(self.req("PUT", f"/v1/library/favorites/character/{STORY_STORY}").status, 404)
        self.ok("DELETE", f"/v1/library/favorites/story/{STORY_STORY}", status=204)
        self.assertEqual([i["id"] for i in self.ok("GET", "/v1/library/favorites").json["items"]], ["chr_soha0001"])
        # a favorite whose title disappeared is skipped
        prefs.set_favorite(self.h.api.db, "persona", "ply_gone0001")
        self.assertEqual([i["id"] for i in self.ok("GET", "/v1/library/favorites").json["items"]], ["chr_soha0001"])

    def test_tags(self):
        self.new_character(tags=["Sword", "Quiet"])
        self.new_character(name="Other Guy", short_name="Other", tags=["sword"])
        items = self.ok("GET", "/v1/library/tags?kind=character").json["items"]
        counts = {i["tag"].lower(): i["count"] for i in items}
        self.assertGreaterEqual(counts["sword"], 2)
        self.assertEqual(items, sorted(items, key=lambda x: (-x["count"], x["tag"].lower())))
        tagged = self.ok("GET", "/v1/titles?tag=SWORD").json["items"]
        self.assertGreaterEqual(len(tagged), 2)


# ---------------------------------------------------------------------- library modules
class ModuleTests(unittest.TestCase):
    def test_decode_max_side_and_default_keeps_size(self):
        data = pic(size=(3000, 30), mode="L", color=1)
        self.assertEqual(Image.open(io.BytesIO(imgs.decode(data))).size, (3000, 30))
        self.assertEqual(Image.open(io.BytesIO(imgs.decode(data, max_side=2048))).size, (2048, 20))

    def test_thumb_cache_path_is_safe(self):
        with self.assertRaises(ValueError):
            thumbs.cache_path("c:/x", "../etc", "img_0123456789ab.png", 256)
        with self.assertRaises(ValueError):
            thumbs.cache_path("c:/x", "chr_abcd1234", "../../a.png", 256)

    def test_placeholder_is_cached_and_plain(self):
        a = thumbs.placeholder_png(64)
        self.assertIs(a, thumbs.placeholder_png(64))
        im = Image.open(io.BytesIO(a))
        self.assertEqual((im.format, im.size), ("PNG", (64, 64)))

    def test_normalize_query(self):
        self.assertEqual(prefs.normalize_query("  a   b \t c "), "a b c")
        self.assertEqual(prefs.normalize_query(None), "")
        self.assertEqual(len(prefs.normalize_query("x" * 300)), 100)


if __name__ == "__main__":
    unittest.main()
