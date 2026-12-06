"""PersistentSession: the chat engine with everything saved in mimir.db and memories fed into part 4.

- The player's message is saved before generating. The reply is saved as 'pending' and updated line by line; a
  crash leaves a 'partial' reply, never nothing.
- After a reply, a memory-extraction job is queued for the background slot. While the player's turn runs, background
  work is paused (cancelled and requeued) so chat always has priority.
- Regenerate makes a sibling reply; branches decide which derived data counts.
"""
import json

from ..engine.engine import Session, Event
from ..engine.output import blocks_to_text
from ..engine.parser import parse, render_for_prompt
from ..engine.prompt import Turn
from . import retrieval

ONCE_KEY = "once_notes"
SUMMARY_AT = 0.7   # queue the next summary when history passes this share of its budget


class PersistentSession(Session):
    def __init__(self, llm, cfg, story, characters, player, store, chat_id, runner=None, rng=None,
                 model_version=""):
        super().__init__(llm, cfg, story, characters, player, rng=rng)
        self.store = store
        self.chat_id = chat_id
        self.runner = runner
        self.model_version = model_version
        self.dangling_user = None     # a saved player message whose reply never finished (crash)
        self.use_memory = True        # False: no memories and no summary in the prompt (used to measure memory)
        self.load()

    # ================================================================ create / load
    @classmethod
    def create(cls, llm, cfg, story, characters, player, store, runner=None, rng=None, title="", model_version=""):
        chat_id = store.create_chat(story.id, player.id, title or story.title)
        s = cls(llm, cfg, story, characters, player, store, chat_id, runner=runner, rng=rng,
                model_version=model_version)
        if story.opening_scene:
            u = store.add_message(chat_id, None, "user", "*arrives*", prompt_text=f"[{player.name}]\n*arrives*",
                                  meta={"opening": True, "player": True})
            store.add_message(chat_id, u, "model", story.opening_scene, prompt_text=story.opening_scene,
                              meta={"opening": True})
            s.load()
        return s

    def load(self):
        """Rebuild the in-memory history from the active branch (after start-up, a branch switch or an edit)."""
        path = self.store.path(self.chat_id)
        for m in path:
            if m["status"] == "pending":          # the program stopped while this reply was being written
                self.store.update_message(m["id"], status="partial")
                m["status"] = "partial"
        self.history = []
        self.dangling_user = None
        story_msgs = [m for m in path if m["role"] in ("user", "model")]
        i = 0
        while i < len(story_msgs):
            m = story_msgs[i]
            nxt = story_msgs[i + 1] if i + 1 < len(story_msgs) else None
            if m["role"] == "user" and nxt and nxt["role"] == "model" and nxt["prompt_text"]:
                opening = bool(m["meta"].get("opening"))
                self.history.append(Turn("user", m["prompt_text"], meta={**_meta_defaults(m["meta"]),
                                                                          "player": not opening,
                                                                          "user_ref": m["id"]}))
                self.history.append(Turn("model", nxt["prompt_text"], meta={"ref": nxt["id"]}))
                self.dangling_user = None          # the story moved on: an older unfinished message is not offered
                i += 2
            else:
                if m["role"] == "user":
                    self.dangling_user = m
                i += 1
        self.history_start = 0
        self._refresh()

    def _refresh(self):
        active = self.store.active_ids(self.chat_id)
        st = self.store.state(self.chat_id, active=active)
        if "present" in st:
            self.present = [c for c in st["present"] if c in self.chars]
            if not self.present:                   # nobody else is here: the scene keeps its last known cast
                self.present = list(self.story.character_ids)
        else:
            self.present = list(self.story.character_ids)
        self.side_notes = [n["text"] for n in self.store.side_notes(self.chat_id, active=active)]
        self.once_notes = list(st.get(ONCE_KEY, []))
        self.state = st
        self._pick_summary(active)

    def _pick_summary(self, active=None):
        self.summary = self._summary_for(self.history_start, active)

    def _summary_for(self, history_start, active=None):
        """The newest summary on the active branch that ends before the first message still in the prompt."""
        if not getattr(self, "use_memory", True) or history_start <= 0 or history_start >= len(self.history):
            return ""
        first_kept = self.history[history_start].meta.get("user_ref")
        if not first_kept:
            return ""
        active = active or self.store.active_ids(self.chat_id)
        for r in self.store.db.query("SELECT * FROM summaries WHERE chat_id=? ORDER BY up_to_message_id DESC, id DESC",
                                     (self.chat_id,)):
            if r["up_to_message_id"] < first_kept and r["up_to_message_id"] in active:
                return r["text"]
        return ""

    # ================================================================ turn wrappers: chat has priority
    def turn(self, raw):
        try:
            yield from super().turn(raw)
        finally:
            self._sync()
            self._resume()

    def regenerate(self):
        try:
            yield from super().regenerate()
        finally:
            self._sync()
            self._resume()

    def _sync(self):
        """If the turn was stopped early (the reader closed the stream), the database already holds the reply but
        the in-memory history may not: reload it, keeping the same history start so the prompt cache stays valid."""
        leaf = self.store.chat(self.chat_id)["active_message_id"]
        last = self.history[-1].meta.get("ref") if self.history else None
        if leaf != last:
            first = None
            if 0 < self.history_start < len(self.history):
                first = self.history[self.history_start].meta.get("user_ref")
            self.load()
            if first:
                for i, t in enumerate(self.history):
                    if t.meta.get("user_ref") == first:
                        self.history_start = i
                        break

    def resume_dangling(self):
        """Write the reply for a saved player message whose reply never finished."""
        if not self.dangling_user:
            yield Event("error", text="(There is no unfinished message.)")
            return
        m, self.dangling_user = self.dangling_user, None
        self._begin_turn()
        try:
            yield from self._story_reply(m["prompt_text"], {**_meta_defaults(m["meta"]), "user_ref": m["id"]})
        finally:
            self._resume()

    def _resume(self):
        if self.runner:
            self.runner.resume()

    # ================================================================ hooks
    def _begin_turn(self):
        if self.runner:
            self.runner.pause()
        self._refresh()

    def _save_user(self, raw, newest, meta):
        parent = self.store.chat(self.chat_id)["active_message_id"]
        clean = {k: v for k, v in meta.items() if k in ("once", "cut_off", "extra")}
        return self.store.add_message(self.chat_id, parent, "user", raw, prompt_text=newest,
                                      meta={**clean, "player": True})

    def _update_user_meta(self, ref, meta):
        if ref is None:
            return
        clean = {k: v for k, v in meta.items() if k in ("once", "cut_off", "extra")}
        with self.store.db.transaction() as c:
            c.execute("UPDATE messages SET meta_json=? WHERE id=?", (json.dumps({**clean, "player": True}), ref))

    def _start_reply(self, meta):
        prev_active = self.store.chat(self.chat_id)["active_message_id"]
        mid = self.store.add_message(self.chat_id, meta["user_ref"], "model", "", status="pending",
                                     model_version=self.model_version)
        return {"id": mid, "prev_active": prev_active}

    def _reply_line(self, ref, blocks):
        text = blocks_to_text(blocks)
        self.store.update_message(ref["id"], raw_text=text, prompt_text=text, blocks=blocks)

    def _finish_reply(self, ref, blocks, meta, complete=True):
        if not blocks:
            # nothing was written: remove the empty reply and go back to where we were. For a new message, the
            # branch goes back to before it (the message stays saved, off the branch).
            self.store.delete_subtree(ref["id"])
            back = ref["prev_active"]
            if back == meta.get("user_ref"):
                back = self.store.message(back)["parent_id"]
            self.store.set_active(self.chat_id, back)
            return
        self.store.update_message(ref["id"], status="complete" if complete else "partial")
        # one-time notes were used by this reply. The record belongs to the PLAYER message that used them, so
        # regenerating the reply keeps them used, and deleting that message brings them back.
        left = [n for n in self.once_notes if n not in meta.get("once", [])]
        if left != self.once_notes or meta.get("once"):
            self.store.add_state(self.chat_id, ONCE_KEY, left, source_message_id=meta.get("user_ref") or ref["id"])
        if complete:
            self.store.add_job(self.chat_id, "extract", ref["id"])
            self._maybe_queue_summary(ref["id"])

    def _maybe_queue_summary(self, model_id):
        st = self.last_stats or {}
        budget, used = st.get("history_budget"), (st.get("parts") or {}).get("part3_history")
        if not budget or not used or used < SUMMARY_AT * budget:
            return
        # the trim will cut history to history_trim_to of its budget: summarise everything that will be cut
        target = budget * self.cfg["prompt"]["history_trim_to"]
        tokens, cut = used, self.history_start
        while cut < len(self.history) - 2 and tokens > target:
            tokens -= self.builder.count(self.history[cut].text) + self.builder.count(self.history[cut + 1].text) + 10
            cut += 2
        last_cut = self.history[cut - 1].meta.get("ref") if cut > 0 else None
        # one summary per trim: only if no summary (or pending summary job) already reaches the cut point
        if not last_cut:
            return
        active = self.store.active_ids(self.chat_id)
        done = any(r[0] >= last_cut and r[0] in active for r in self.store.db.query(
            "SELECT up_to_message_id FROM summaries WHERE chat_id=?", (self.chat_id,)))
        queued = any(r[0] >= last_cut and r[0] in active for r in self.store.db.query(
            "SELECT message_id FROM jobs WHERE chat_id=? AND type='summary' AND status IN ('pending','running')",
            (self.chat_id,)))
        if not done and not queued:
            self.store.add_job(self.chat_id, "summary", last_cut)

    def _context_lines(self, newest):
        """Memories, moods, relationships and place for part 4."""
        if not self.use_memory:
            self.last_memories = []
            return []
        lines = []
        st = self.state
        place = [f"{k}: {st[k]}" for k in ("location", "time", "weather") if st.get(k)]
        if place:
            lines.append("Scene: " + "; ".join(place) + ".")
        moods = [f"{c.short_name} {st[f'mood:{c.short_name}']}" for cid, c in self.chars.items()
                 if cid in self.present and st.get(f"mood:{c.short_name}")]
        if moods:
            lines.append("Current moods: " + ", ".join(moods) + ".")
        rels = []
        for r in self.store.relationships(self.chat_id):
            if r["from_id"] in self.present and (r["to_id"] in self.present or r["to_id"] == self.player.id):
                to = self.player.name if r["to_id"] == self.player.id else self.chars[r["to_id"]].short_name
                rels.append(f"{self.chars[r['from_id']].short_name} toward {to}: {r['mood'] or r['label']}"
                            + (f" ({r['reason']})" if r["reason"] else ""))
        if rels:
            lines.append("Relationships: " + "; ".join(rels[-6:]) + ".")
        last_reply = next((t.text for t in reversed(self.history) if t.role == "model"), "")
        # what the prompt history will really contain this turn (after any trim), not just "since history_start"
        budget = (self.last_stats or {}).get("history_budget") or int(self.cfg["prompt"]["context"] * 0.6)
        start = self.builder.trim_start(self.history, self.history_start, budget, self.keep_state)
        visible = [t.meta.get("ref") or t.meta.get("user_ref") for t in self.history[start:]]
        picked = retrieval.retrieve(self.store, self.chat_id, newest + "\n" + last_reply[-800:],
                                    present_ids=self.present, visible_message_ids=[v for v in visible if v],
                                    count=self.builder.count)
        lines += retrieval.format_memories(picked, self.chars, self.present)
        self.last_memories = [m["id"] for m, _ in picked]
        return lines

    def _apply_notes(self, notes):
        """Same behaviour as the in-memory engine, then sync side notes and one-time notes to the database."""
        before_once = list(self.once_notes)
        new, msgs = super()._apply_notes(notes)
        rows = self.store.side_notes(self.chat_id)
        keep = list(self.side_notes)
        source = self._note_source or self._last_user_message()
        for r in rows:                                   # removed or cleared: recorded on this branch only
            if r["text"] in keep:
                keep.remove(r["text"])
            else:
                self.store.deactivate_side_note(r["id"], source_message_id=source)
        for text in keep:                                # what is left in keep is new
            self.store.add_side_note(self.chat_id, text, source_message_id=source)
        if self.once_notes != before_once:
            self.store.add_state(self.chat_id, ONCE_KEY, self.once_notes, source_message_id=source)
        return new, msgs

    def _last_user_message(self):
        for m in reversed(self.store.path(self.chat_id)):
            if m["role"] == "user":
                return m["id"]
        return None

    def _log_side_note(self, texts, reply_blocks):
        """Side-note-only exchanges are saved permanently, but off the story branch (never story events)."""
        leaf = self.store.chat(self.chat_id)["active_message_id"]
        u = self.store.add_message(self.chat_id, leaf, "note_user", " / ".join(texts), make_active=False)
        self.store.add_message(self.chat_id, u, "note_reply", blocks_to_text(reply_blocks), blocks=reply_blocks,
                               make_active=False)

    # ================================================================ branches and edits
    def _own_message(self, message_id):
        if not self.store.owns(self.chat_id, message_id):
            raise KeyError(f"message {message_id} is not in this chat")   # chats never leak into each other

    def switch_to(self, message_id):
        """Make the branch through message_id active (its newest leaf)."""
        self._own_message(message_id)
        self.store.set_active(self.chat_id, self.store.leaf_of(message_id))
        self.load()

    def edit_message(self, message_id, new_raw):
        """Edit a message. The latest player message -> new sibling and a new reply (yields events).
        An older message -> changed in place, old text kept, derived data and summaries rebuilt in the background."""
        self._own_message(message_id)
        m = self.store.message(message_id)
        path = self.store.path(self.chat_id)
        story = [x for x in path if x["role"] in ("user", "model")]
        latest_user = next((x for x in reversed(story) if x["role"] == "user"), None)
        latest_model = story[-1] if story and story[-1]["role"] == "model" else None
        if m["role"] == "user" and latest_user and m["id"] == latest_user["id"]:
            before = self.store.chat(self.chat_id)["active_message_id"]
            self.store.set_active(self.chat_id, m["parent_id"])
            self.load()
            got = False
            for ev in self.turn(new_raw):
                got = got or ev.kind == "line"
                yield ev
            if not got:                                   # the new version failed: keep the old branch
                self.store.set_active(self.chat_id, before)
                self.load()
            return
        blocks = None
        if m["role"] == "user":
            p = parse(new_raw)
            prompt_text = self.builder.player_message(render_for_prompt(p, self.player.name))
        else:
            blocks = self._parse_reply(new_raw)
            if blocks is None:
                yield Event("error", text="(That reply is not in Mimir's format, so it was not changed.)")
                return
            prompt_text = blocks_to_text(blocks)
        if latest_model and m["id"] == latest_model["id"]:
            # editing the latest reply makes a new sibling (the old one stays as a branch)
            new = self.store.add_message(self.chat_id, m["parent_id"], "model", prompt_text, prompt_text=prompt_text,
                                         blocks=blocks, model_version="edited")
            self.store.add_job(self.chat_id, "extract", new)
            self.load()
            yield Event("done", stats={"edited": message_id, "new_sibling": new})
            return
        gone = self.store.edit_in_place(message_id, new_raw, prompt_text, blocks=blocks)
        if m["role"] == "user":                          # the edited message's own side notes, re-read
            for n in parse(new_raw).side_notes:
                if n.action == "add" and not n.once:
                    self.store.add_side_note(self.chat_id, n.text, source_message_id=message_id)
        active = self.store.active_ids(self.chat_id)
        for up_to in gone:                               # rebuild the summaries the edit made wrong
            if up_to in active:
                self.store.add_job(self.chat_id, "summary", up_to)
        # re-extract the replies affected by the edit (this message if it is a reply, or the replies after it)
        targets = [message_id] if m["role"] == "model" else [c["id"] for c in self.store.children(message_id)
                                                             if c["role"] == "model"]
        for t in targets:
            self.store.add_job(self.chat_id, "extract", t)
        self.load()
        yield Event("done", stats={"edited": message_id, "reextract": targets})

    def delete_from(self, message_id):
        """Delete a message and everything after it on its branch."""
        self._own_message(message_id)
        ids = self.store.delete_subtree(message_id)
        self.load()
        return ids

    # ================================================================ memory controls
    def memory_list(self):
        return self.store.memories(self.chat_id)

    def memory_add(self, text, known_by="everyone", pinned=False, importance=3):
        return self.store.add_memory(self.chat_id, text, known_by=known_by, pinned=pinned, importance=importance)

    def memory_edit(self, memory_id, text):
        self._own(memory_id)
        self.store.edit_memory(memory_id, text=text)

    def memory_pin(self, memory_id, pinned=True):
        self._own(memory_id)
        self.store.pin_memory(memory_id, pinned)

    def memory_delete(self, memory_id):
        self._own(memory_id)
        self.store.delete_memory(memory_id)

    def _own(self, memory_id):
        m = self.store.memory(memory_id)
        if not m or m["chat_id"] != self.chat_id:
            raise KeyError(f"memory {memory_id} is not in this chat")   # chats never leak into each other

    def _parse_reply(self, text):
        from ..engine.output import LineValidator
        v = LineValidator(speakers={c.short_name: cid for cid, c in self.chars.items()},
                          player_name=self.player.name, minors_present=self.minors_present())
        blocks = []
        for line in [l for l in text.splitlines() if l.strip()]:
            chk = v.check(line)
            if not chk.ok:
                return None
            blocks.append(chk.block)
        return blocks or None

    def set_present(self, character_ids):
        # recorded on the player's message, so regenerating the reply keeps it
        source = self._last_user_message() or self.store.chat(self.chat_id)["active_message_id"]
        self.store.add_state(self.chat_id, "present", [c for c in character_ids if c in self.chars],
                             source_message_id=source)
        self._refresh()


def _meta_defaults(meta):
    return {"once": meta.get("once", []), "cut_off": meta.get("cut_off", False), "extra": meta.get("extra", [])}
