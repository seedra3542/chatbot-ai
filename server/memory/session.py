"""PersistentSession: the chat engine with everything saved in mimir.db and memories fed into part 4.

- The player's message is saved before generating. The reply is saved as 'pending' and updated line by line; a
  crash leaves a 'partial' reply, never nothing. A stop (request_stop(), or closing the event generator early) keeps
  what was shown as a normal reply with meta {"stopped": true}.
- After a reply, a memory-extraction job is queued for the background slot. While the player's turn runs, background
  work is paused (cancelled and requeued) so chat always has priority.
- Regenerate makes a sibling reply; branches decide which derived data counts.
- Phase 4: message actions (copy, swipe, continue, delete with a trash, branch, pin, rate, resend, auto progress),
  per-chat settings, user notes and starting scenarios. Actions that write a reply are generators of Events, like
  turn(); the others return plain values.
- Phase 4 part B: panel() (status line and info card from saved state, server/memory/panel.py); relationship scores
  in part 4; [improvements] prewarm_trim (_after_reply: the next trim is prepared and cached while the player types)
  and recall_near_newest (_near_newest: the 1-2 most relevant memories next to the newest message).
"""
import json
import re
import threading
import time

from ..engine import content, safety
from ..engine.engine import Session, Event, _note
from ..engine.output import blocks_to_text
from ..engine.parser import parse, render_for_prompt
from ..engine.prompt import Turn
from . import extract, retrieval
from .store import check_setting

ONCE_KEY = "once_notes"
SUMMARY_AT = 0.85  # prepare the next summary when history passes this share of its budget (once per trim)
MAX_NOTE_CHARS = 1000
MAX_PIN_CHARS = 2000
PIN_DEFAULT_CHARS = 300
MAX_RATING_NOTE = 1000
AUTO_PROMPT = ("[Time passes. Nobody waits for {player}: move the scene on a little - time, the place, what the "
               "characters do - without writing {player}'s words, actions, thoughts or decisions.]")


class PersistentSession(Session):
    def __init__(self, llm, cfg, story, characters, player, store, chat_id, runner=None, rng=None,
                 model_version=""):
        super().__init__(llm, cfg, story, characters, player, rng=rng)
        self.store = store
        self.chat_id = chat_id
        self.runner = runner
        self.model_version = model_version
        self.dangling_user = None     # a saved player message whose reply never finished (crash, stop, delete)
        self.last_edit = None         # what the last edit_message did: {"message_id", "changed", "new_id", "answered"}
        self._note_links = None
        self.use_memory = True        # False: no memories and no summary in the prompt (used to measure memory)
        self._prewarm = None          # improvement 2: the trim being prepared while the player types (_after_reply)
        self.last_prewarm = None      # what happened to it when the next message came (_take_prewarm)
        self.last_near_newest = ""    # improvement 3: the [Remember: ...] line of the last turn
        self.store.purge_trash(chat_id=chat_id)          # the trash keeps deletions for 30 days
        self.load()

    # ================================================================ create / load
    @classmethod
    def create(cls, llm, cfg, story, characters, player, store, runner=None, rng=None, title="", model_version="",
               scenario_id=None, settings=None):
        """Start a new chat. settings: the account's defaults for new chats (settings.json chat_defaults, or the whole
        settings dict). scenario_id: which starting scenario opens the chat (default: settings' scenario_id, then
        "default"). The opening is the scenario's text; if that is empty, the character's greeting (character mode);
        if there is none, the chat starts empty. The scenario's present and state are recorded on the opening."""
        defaults = settings.get("chat_defaults") if isinstance(settings, dict) and \
            isinstance(settings.get("chat_defaults"), dict) else (settings or {})
        sid = scenario_id or defaults.get("scenario_id") or "default"
        scen = next((x for x in story.starting_scenarios if x.get("id") == sid), None)
        if scen is None:
            if sid != "default":
                raise ValueError(f"this story has no starting scenario called {sid!r}")
            scen = {"id": "default", "name": "Default", "text": "", "present": list(story.character_ids), "state": {}}
        chat_id = store.create_chat(story.id, player.id, title or story.title, settings=settings)
        store.set_chat_settings(chat_id, scenario_id=sid, persona_id=player.id)
        s = cls(llm, cfg, story, characters, player, store, chat_id, runner=runner, rng=rng,
                model_version=model_version)
        text = (scen.get("text") or "").strip()
        if not text and story.mode == "character" and len(story.character_ids) == 1:
            ch = characters.get(story.character_ids[0])
            text = (getattr(ch, "greeting", "") or "").strip()
        source = None
        if text:
            u = store.add_message(chat_id, None, "user", "*arrives*", prompt_text=f"[{player.name}]\n*arrives*",
                                  meta={"opening": True, "player": True})
            source = store.add_message(chat_id, u, "model", text, prompt_text=text,
                                       blocks=s._parse_reply(text) or [], meta={"opening": True, "scenario_id": sid})
        present = [c for c in scen.get("present") or [] if c in characters]
        cast_names = {c.short_name for c in characters.values()}
        panel = [f["key"] for f in story.panel_fields if isinstance(f, dict) and f.get("key")]
        state = [(k, v) for k, v in (scen.get("state") or {}).items()
                 if extract.allowed_key(k, cast_names, panel)]     # never engine keys (present, once_notes)
        if source is not None or state or (present and present != list(story.character_ids)):
            if present:
                store.add_state(chat_id, "present", present, source_message_id=source)
            for k, v in state:
                store.add_state(chat_id, k, v, source_message_id=source)
        s.load()
        return s

    def load(self):
        """Rebuild the in-memory history from the active branch (after start-up, a branch switch or an edit)."""
        self._cancel_prewarm()                    # a prepared trim is for the old history: drop it
        self._apply_settings(self.store.chat_settings(self.chat_id))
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

    def _apply_settings(self, st):
        self._settings = st
        self._length_profile = st["length"]
        self.builder.set_style(st["depth"], st["writing_style"], st["writing_style_text"])

    @property
    def length_profile(self):
        return getattr(self, "_length_profile", "normal")

    @length_profile.setter
    def length_profile(self, value):
        """Setting it (as the Phase 3 CLI does) saves it in the chat settings, so a reload keeps it."""
        if getattr(self, "store", None) is not None and getattr(self, "_settings", None) is not None:
            if check_setting("length", value) != self._settings.get("length"):
                self._apply_settings(self.store.set_chat_settings(self.chat_id, length=value))
                return
        self._length_profile = check_setting("length", value)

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
            self._sync()
            self._resume()

    def _resume(self):
        if self.runner:
            self.runner.resume()

    # ================================================================ hooks
    def _begin_turn(self):
        super()._begin_turn()
        self._note_links = None       # what a side-note-only message does to the notes (see _apply_notes)
        self._take_prewarm()          # chat has priority: a running prewarm stops now (a finished one is used)
        if self.runner:
            self.runner.pause()
        self._refresh()

    def _story_parent(self):
        """Where the next player message goes: the active leaf, or, if that is an unfinished player message, beside
        it (never two player messages in a row on a branch)."""
        leaf = self.store.chat(self.chat_id)["active_message_id"]
        if leaf is not None:
            m = self.store.message(leaf)
            if m["role"] == "user":
                return m["parent_id"]
        return leaf

    def _save_user(self, raw, newest, meta):
        clean = {k: v for k, v in meta.items() if k in ("once", "cut_off", "extra")}
        mid = self.store.add_message(self.chat_id, self._story_parent(), "user", raw, prompt_text=newest,
                                     meta={**clean, "player": True})
        self._carry_present(mid)
        return mid

    def _carry_present(self, message_id):
        """A new player message saved BESIDE an unanswered one leaves that message's branch, and with it a /present
        choice recorded there. Record the cast the scene has now on the new message, so it is not lost. (Side notes
        are carried over the same way by _apply_notes.)"""
        st = self.store.state(self.chat_id)
        if "present" in st:
            now_there = [c for c in st["present"] if c in self.chars] or list(self.story.character_ids)
        else:
            now_there = list(self.story.character_ids)
        if list(self.present) != now_there:
            self.store.add_state(self.chat_id, "present", list(self.present), source_message_id=message_id)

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

    def _finish_reply(self, ref, blocks, meta, complete=True, stopped=False):
        if not blocks:
            # nothing was written: remove the empty reply and go back to where we were. For a new message, the
            # branch goes back to before it (the message stays saved, off the branch) - unless I stopped it: then
            # the message stays where it is, unanswered (resume or resend can answer it).
            self.store.delete_subtree(ref["id"])
            back = ref["prev_active"]
            if back == meta.get("user_ref") and not stopped:
                back = self.store.message(back)["parent_id"]
            self.store.set_active(self.chat_id, back)
            return
        if stopped:
            m = self.store.message(ref["id"])
            self.store.update_message(ref["id"], status="complete", meta={**m["meta"], "stopped": True})
        else:
            self.store.update_message(ref["id"], status="complete" if complete else "partial")
        # one-time notes were used by this reply. The record belongs to the PLAYER message that used them, so
        # regenerating the reply keeps them used, and deleting that message brings them back.
        left = [n for n in self.once_notes if n not in meta.get("once", [])]
        if left != self.once_notes or meta.get("once"):
            self.store.add_state(self.chat_id, ONCE_KEY, left, source_message_id=meta.get("user_ref") or ref["id"])
        if complete or stopped:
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
        if not last_cut:
            return
        # ONE summary per trim cycle: skip if a summary (or summary job) on this branch already reaches past the
        # start of the current history window, i.e. one was prepared since the last trim
        window_start = self.history[self.history_start].meta.get("user_ref") if self.history else None
        active = self.store.active_ids(self.chat_id)
        reach = [r[0] for r in self.store.db.query("SELECT up_to_message_id FROM summaries WHERE chat_id=?",
                                                    (self.chat_id,)) if r[0] in active]
        reach += [r[0] for r in self.store.db.query(
            "SELECT message_id FROM jobs WHERE chat_id=? AND type='summary' AND status IN ('pending','running')",
            (self.chat_id,)) if r[0] in active]
        if window_start and any(x > window_start for x in reach):
            return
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
        # Under the under-18 rules (content level "none"), romantic relationship words and memories stored while the
        # level was higher (an age was edited, a card turned childlike) are not sent to the model.
        no_romance = self.minors_present()

        def romantic(text):
            return bool(text) and (safety.sexual_or_romantic(text) or safety.romance_level(text, negation_aware=False) > 0)

        rels = []
        for r in self.store.relationships(self.chat_id):
            if r["from_id"] in self.chars and r["from_id"] in self.present and \
                    (r["to_id"] in self.present or r["to_id"] == self.player.id) and \
                    (r["to_id"] == self.player.id or r["to_id"] in self.chars):
                to = self.player.name if r["to_id"] == self.player.id else self.chars[r["to_id"]].short_name
                feel = r["mood"] or r["label"]
                reason = r["reason"]
                if no_romance:
                    feel = "" if romantic(feel) else feel
                    reason = "" if romantic(reason) else reason
                if r.get("score"):                       # Phase 4 part B: the score, when it is not 0
                    feel = f"{feel} ({r['score']:+d})" if feel else f"{r['score']:+d}"
                if no_romance and not feel and not reason:
                    continue
                rels.append(f"{self.chars[r['from_id']].short_name} toward {to}: {feel}"
                            + (f" ({reason})" if reason else ""))
        if rels:
            lines.append("Relationships: " + "; ".join(rels[-6:]) + ".")
        last_reply = next((t.text for t in reversed(self.history) if t.role == "model"), "")
        # what the prompt history will really contain this turn (after any trim), not just "since history_start"
        budget = (self.last_stats or {}).get("history_budget") or int(self.cfg["prompt"]["context"] * 0.6)
        start = self.builder.trim_start(self.history, self.history_start, budget, self.keep_state)
        visible = [t.meta.get("ref") or t.meta.get("user_ref") for t in self.history[start:]]
        names = [self.player.name] + [n for c in self.chars.values() for n in (c.short_name, c.name)]
        details = []
        picked = retrieval.retrieve(self.store, self.chat_id, newest, context=last_reply[-800:], names=names,
                                    present_ids=self.present, visible_message_ids=[v for v in visible if v],
                                    count=self.builder.count, details=details)
        if no_romance:
            picked = [(m, w) for m, w in picked if not romantic(m["text"])]
            details[:] = [d for d in details if not romantic(d["memory"]["text"])]
        lines += retrieval.format_memories(picked, self.chars, self.present)
        self.last_memories = [m["id"] for m, _ in picked]
        self._retrieved = {"key": self._retrieval_key(newest), "details": details,
                           "visible": {v for v in visible if v}}
        return lines

    # ================================================================ improvement 2: faster trim turns
    def _after_reply(self, bp):
        """Called by the engine after a story reply is stored (bp: that reply's BuiltPrompt). With [improvements]
        prewarm_trim on: if history is over its budget, or within prewarm_slack_tokens of it (so the next message and
        reply would cross it), the trim is prepared now instead of on the next turn:
        1. the summary that covers the cut is queued now if it is not there yet (it is written on the background
           slot while the player reads and types);
        2. a background thread waits until this chat's background jobs are done, builds the prompt prefix of the
           trimmed history (system + summary + kept history, without a new message) and sends it to the chat slot
           with n_predict 0, so llama-server has it cached (llama.cpp server README: "When 0, no tokens will be
           generated but the prompt is evaluated into the cache");
        3. when the player sends the next message (_begin_turn), the thread is stopped at once if it is still
           running (its request is closed; chat has priority). Only if it finished, and nothing changed since, the
           history window moves to the trimmed start, so the next prompt matches the cached prefix. Otherwise the
           engine trims on its own, exactly as before.
        Returns the plan (a dict) when a prewarm was started, else None."""
        self._cancel_prewarm()
        if not self._improvement("prewarm_trim") or bp is None or len(self.history) < 4:
            return None
        budget = int(getattr(bp, "history_budget", 0) or 0)
        if budget <= 0:
            return None
        slack = int(self._improvement("prewarm_slack_tokens", 400))
        sizes = [self.builder.count(self.builder.history_text(t, self.keep_state)) + 5 for t in self.history]
        total = sum(sizes[self.history_start:])
        if total <= budget - slack:
            return None
        target = budget * self.cfg["prompt"]["history_trim_to"]
        start = self.history_start
        while start < len(self.history) - 2 and total > target:     # whole exchanges; the last one always stays
            total -= sum(sizes[start:start + 2])
            start += 2
        if start <= self.history_start:
            return None
        first_kept = self.history[start].meta.get("user_ref")
        last_cut = self.history[start - 1].meta.get("ref")
        if not first_kept or not last_cut:
            return None
        if self.use_memory:
            self._ensure_summary(last_cut)
        plan = {"start": start, "first_kept": first_kept, "last_cut": last_cut, "key": self._history_key(),
                "turns": [Turn(t.role, t.text, state=t.state, meta=dict(t.meta)) for t in self.history],
                "reply_budget": self.length()["max_reply_tokens"], "use_memory": self.use_memory}
        pw = _Prewarm(plan)
        self._prewarm = pw
        pw.thread = threading.Thread(target=self._prewarm_worker, args=(pw,), name="mimir-prewarm", daemon=True)
        pw.thread.start()
        return plan

    def _history_key(self):
        last = self.history[-1].meta.get("ref") if self.history else None
        return (len(self.history), last, self.history_start, self.chat_id)

    def _ensure_summary(self, last_cut):
        """Queue a summary up to last_cut unless one exists (or is being written) for exactly that point."""
        active = self.store.active_ids(self.chat_id)
        if any(r[0] == last_cut for r in self.store.db.query(
                "SELECT up_to_message_id FROM summaries WHERE chat_id=?", (self.chat_id,))):
            return
        if self.store.db.one("SELECT 1 FROM jobs WHERE chat_id=? AND type='summary' AND message_id=? AND "
                             "status IN ('pending','running')", (self.chat_id, last_cut)):
            return
        if last_cut in active:
            self.store.add_job(self.chat_id, "summary", last_cut)

    def _jobs_busy(self):
        if self.runner is None:
            return False          # nothing runs them (tests, tools): do not wait
        return bool(self.store.db.one("SELECT 1 FROM jobs WHERE chat_id=? AND status IN ('pending','running')",
                                      (self.chat_id,)))

    def _prewarm_worker(self, pw, wait_s=300):
        """Background thread: wait for this chat's jobs (the summary for the cut, the reply's extraction), then send
        the trimmed prefix to the chat slot with n_predict 0. Read-only on the session; the chat thread applies it."""
        try:
            t0 = time.time()
            while self._jobs_busy():
                if pw.cancel.wait(0.2):
                    pw.status = "cancelled"
                    return
                if time.time() - t0 > wait_s:
                    pw.status = "timeout"
                    return
            if pw.cancel.is_set():
                pw.status = "cancelled"
                return
            plan = pw.plan
            summary = self._summary_before(plan["first_kept"]) if plan["use_memory"] else ""
            present = self._present_from_store()
            prefix = self._trimmed_prefix(plan, present, summary)
            if prefix is None:
                pw.status = "skipped"
                return
            pw.prefix = prefix
            t1 = time.perf_counter()
            gen = self.llm.stream(prefix, slot=self.cfg["server"]["chat_slot"], n_predict=0, sampling={},
                                  on_open=pw.opened)
            finished = False
            try:
                for _piece, fin in gen:
                    if pw.cancel.is_set():
                        break
                    if fin is not None:
                        finished = True
                        pw.timings = (fin or {}).get("timings") or {}
                        break
            finally:
                gen.close()
            if pw.cancel.is_set() or not finished:
                pw.status = "cancelled"
                return
            pw.seconds = round(time.perf_counter() - t1, 3)
            pw.result = {"start": plan["start"], "summary": summary, "present": present}
            pw.status = "done"
        except Exception as e:                   # a failed prewarm only loses the speed-up
            pw.status = "cancelled" if pw.cancel.is_set() else f"failed: {type(e).__name__}: {e}"

    def _summary_before(self, first_kept):
        """What _summary_for will pick once the window starts at first_kept (read-only)."""
        active = self.store.active_ids(self.chat_id)
        for r in self.store.db.query("SELECT * FROM summaries WHERE chat_id=? ORDER BY up_to_message_id DESC, id DESC",
                                     (self.chat_id,)):
            if r["up_to_message_id"] < first_kept and r["up_to_message_id"] in active:
                return r["text"]
        return ""

    def _present_from_store(self):
        """The cast _refresh will read for the next turn (read-only)."""
        st = self.store.state(self.chat_id)
        if "present" in st:
            return [c for c in st["present"] if c in self.chars] or list(self.story.character_ids)
        return list(self.story.character_ids)

    def _trimmed_prefix(self, plan, present, summary):
        """The next turn's prompt up to (not including) the new message, built by the engine's own builder from the
        trimmed history. None if the builder would trim differently."""
        from ..engine.prompt import TURN_OPEN
        bp = self.builder.build(history=plan["turns"], history_start=plan["start"], present_ids=present, part4="",
                                newest="", summary=summary, keep_state=self.keep_state,
                                reply_budget=plan["reply_budget"])
        if bp.history_start != plan["start"]:
            return None
        cut = bp.text.rfind(TURN_OPEN.format(role="user"))
        return bp.text[:cut] if cut > 0 else None

    def _cancel_prewarm(self):
        """Stop a running prewarm now (closes its request) and forget it."""
        pw = getattr(self, "_prewarm", None)
        self._prewarm = None
        if pw is not None:
            pw.stop()
        return pw

    def _take_prewarm(self):
        """Called when the player sends something: stop the prewarm at once; if it had finished and nothing changed
        since, move the history window to the trimmed start (the prompt then matches the cached prefix)."""
        pw = self._cancel_prewarm()
        self.last_prewarm = None
        if pw is None:
            return False
        applied = pw.status == "done" and pw.result is not None and pw.plan["key"] == self._history_key()
        if applied:
            self.history_start = pw.result["start"]
        self.last_prewarm = {"status": pw.status, "applied": applied, "start": pw.plan["start"],
                             "seconds": pw.seconds, "timings": pw.timings}
        return applied

    # ================================================================ panel (Phase 4 part B)
    def panel(self, message_id=None):
        """The status line and info card at a reply (default: the latest), from saved state only:
        {"status": str, "card": [sections]} (server/memory/panel.py)."""
        from . import panel as panel_mod
        if message_id is not None:
            self._live(message_id)          # a message in the trash has no panel (ValueError, as other actions)
        return panel_mod.panel_at(self.store, self.chat_id, self.story, self.player, self.chars, message_id)

    # ================================================================ improvement 3: memories next to the newest message
    def _improvement(self, key, default=False):
        return (self.cfg.get("improvements") or {}).get(key, default)

    def _retrieval_key(self, newest):
        last = self.history[-1].meta.get("ref") if self.history else None
        return (newest, tuple(self.present), len(self.history), last, self.history_start, self.use_memory)

    def _near_newest(self, newest):
        """[improvements] recall_near_newest: the 1-2 most relevant memories as a short "[Remember: ...]" line, for the
        engine to put right next to the newest message (the untrained model uses what is close to the question far
        more than what is in part 4). Only memories that clearly match the player's message (relevance at least
        near_newest_min_relevance, and at least two shared words), that someone present knows, and that are not
        already in the visible history (unless they replaced an older fact). Returns '' when there is none or the
        flag is off. Uses this turn's retrieval from _context_lines (run again if it was for another message)."""
        self.last_near_newest = ""
        if not self._improvement("recall_near_newest") or not self.use_memory:
            return ""
        got = getattr(self, "_retrieved", None)
        if not got or got.get("key") != self._retrieval_key(newest):
            self._context_lines(newest)
            got = getattr(self, "_retrieved", None) or {}
        min_rel = float(self._improvement("near_newest_min_relevance", 0.5))
        limit = max(0, int(self._improvement("near_newest_max", 2)))
        names = [self.player.name] + [n for c in self.chars.values() for n in (c.short_name, c.name)]
        query = _content_words(retrieval._strip(newest, names))
        recent = _content_words(" ".join(t.text for t in self.history[-2:]))
        picked = []
        for d in got.get("details") or []:
            m = d["memory"]
            if len(picked) >= limit:
                break
            if d["relevance"] < min_rel:
                continue
            words = _content_words(retrieval._strip(m["text"], names))
            if len(words & query) < 2 and not m["pinned"]:
                continue                                  # a one-word match is not "clearly about" the question
            if m["source_message_id"] in got.get("visible", ()) and not m["supersedes_id"]:
                continue                                  # it is right there in the history already
            if words and len(words & recent) / len(words) >= 0.8:
                continue                                  # the last exchange says it already
            picked.append((m, d["who"]))
        if not picked:
            return ""
        lines = retrieval.format_memories(picked, self.chars, self.present)[1:]
        self.last_near_newest = "[Remember: " + " ".join(l[2:] for l in lines) + "]"
        return self.last_near_newest

    def _apply_notes(self, notes):
        """Same behaviour as the in-memory engine, then sync side notes and one-time notes to the database."""
        before_once = list(self.once_notes)
        new, msgs = super()._apply_notes(notes)
        rows = self.store.side_notes(self.chat_id)
        keep = list(self.side_notes)
        source = self._note_source or self._last_user_message()
        # A side-note-only message has no story message of its own: its changes are recorded on the last player
        # message (the anchor) and listed in the note_user message's meta (_log_side_note), so deleting that
        # exchange takes them back and editing the anchor keeps them.
        links = {"anchor": source, "added": [], "removed": [], "off": []} if self._note_source is None else None
        for r in rows:                                   # removed or cleared
            if r["text"] in keep:
                keep.remove(r["text"])
            elif r["origin"] == "settings":              # a note from the settings is off on every branch
                self.store.set_side_note_active(r["id"], False)
                if links is not None:
                    links["off"].append(r["id"])
            else:                                        # a () note: recorded on this branch only
                self.store.deactivate_side_note(r["id"], source_message_id=source)
                if links is not None:
                    links["removed"].append(r["id"])
        for text in keep:                                # what is left in keep is new
            nid = self.store.add_side_note(self.chat_id, text, source_message_id=source)
            if links is not None:
                links["added"].append(nid)
        if self.once_notes != before_once:
            self.store.add_state(self.chat_id, ONCE_KEY, self.once_notes, source_message_id=source)
        if links is not None and (links["added"] or links["removed"] or links["off"]):
            self._note_links = links
        return new, msgs

    def _last_user_message(self):
        for m in reversed(self.store.path(self.chat_id)):
            if m["role"] == "user":
                return m["id"]
        return None

    def _log_side_note(self, texts, reply_blocks):
        """Side-note-only exchanges are saved permanently, but off the story branch (never story events)."""
        leaf = self.store.chat(self.chat_id)["active_message_id"]
        links, self._note_links = getattr(self, "_note_links", None), None
        u = self.store.add_message(self.chat_id, leaf, "note_user", " / ".join(texts), make_active=False,
                                   meta={"notes": links} if links else None)
        self.store.add_message(self.chat_id, u, "note_reply", blocks_to_text(reply_blocks), blocks=reply_blocks,
                               make_active=False)

    # ---------------------------------------------------------------- continue hooks
    def _start_continue(self, model_turn):
        mid = model_turn.meta.get("ref")
        m = self.store.message(mid)
        prior = [l.strip() for l in m["prompt_text"].splitlines() if l.strip()]
        while prior and prior[-1].startswith("("):
            prior.pop()
        blocks = list(m["blocks"]) or (self._parse_reply(m["prompt_text"]) or [])
        blocks = [b if isinstance(b, dict) else b.to_dict() for b in blocks]
        while blocks and blocks[-1].get("type") == "note":
            blocks.pop()
        return {"id": mid, "old_text": m["raw_text"], "prior": prior, "blocks": blocks, "saved": False,
                "meta": m["meta"], "opening": bool(m["meta"].get("opening"))}

    def _continue_text(self, ref, new_blocks):
        return "\n".join(ref["prior"] + [blocks_to_text([b]) for b in new_blocks])

    def _continue_line(self, ref, new_blocks):
        if not ref["saved"]:                              # the old text is kept once, before the first change
            self.store.save_version(ref["id"], ref["old_text"])
            ref["saved"] = True
        text = self._continue_text(ref, new_blocks)
        self.store.update_message(ref["id"], raw_text=text, prompt_text=text,
                                  blocks=ref["blocks"] + [b.to_dict() for b in new_blocks])

    def _finish_continue(self, ref, prior_lines, new_blocks, stopped=False):
        meta = {**ref["meta"], "continued": ref["meta"].get("continued", 0) + 1}
        if stopped:
            meta["stopped"] = True
        self.store.update_message(ref["id"], status="complete", meta=meta)
        if not ref["opening"]:                            # the opening's state comes from the starting scenario
            self.store.clear_derived(ref["id"])
            self.store.add_job(self.chat_id, "extract", ref["id"])
        self._queue_summaries(self.store.drop_summaries_from(ref["id"]))
        return self._continue_text(ref, new_blocks)

    # ================================================================ helpers for actions
    def _own_message(self, message_id):
        if not self.store.owns(self.chat_id, message_id):
            raise KeyError(f"message {message_id} is not in this chat")   # chats never leak into each other

    def _live(self, message_id):
        """The message, if it belongs to this chat and is not in the trash."""
        self._own_message(message_id)
        m = self.store.message(message_id)
        if m["deleted_at"] is not None:
            raise ValueError(f"message {message_id} is in the trash")
        return m

    def _queue_summaries(self, up_tos):
        active = self.store.active_ids(self.chat_id)
        for up_to in up_tos:
            if up_to in active:
                self.store.add_job(self.chat_id, "summary", up_to)

    @staticmethod
    def _relay(gen, seen):
        """Pass a generator's events on; closing this one closes the inner one too (a stop)."""
        try:
            for ev in gen:
                if ev.kind == "line":
                    seen.append(ev)
                yield ev
        finally:
            gen.close()

    def _latest_reply(self):
        path = self.store.path(self.chat_id)
        story = [x for x in path if x["role"] in ("user", "model")]
        return story[-1] if story and story[-1]["role"] == "model" else None

    # ================================================================ branches and edits
    def switch_to(self, message_id):
        """Make the branch through message_id active (its newest leaf)."""
        self._live(message_id)
        self.store.set_active(self.chat_id, self.store.leaf_of(message_id))
        self.load()

    def edit_message(self, message_id, new_raw):
        """Edit a message. The latest player message -> new sibling and a new reply (yields events).
        An older message -> changed in place, old text kept, derived data and summaries rebuilt in the background."""
        m = self._live(message_id)
        path = self.store.path(self.chat_id)
        story = [x for x in path if x["role"] in ("user", "model")]
        latest_user = next((x for x in reversed(story) if x["role"] == "user"), None)
        latest_model = story[-1] if story and story[-1]["role"] == "model" else None
        self.last_edit = {"message_id": message_id, "changed": False, "new_id": None, "answered": False}
        if m["role"] == "user" and latest_user and m["id"] == latest_user["id"]:
            before = self.store.chat(self.chat_id)["active_message_id"]
            self.store.set_active(self.chat_id, m["parent_id"])
            self.load()
            seen, stopped = [], False
            try:
                for ev in self._relay(self.turn(new_raw), seen):
                    if ev.kind == "done" and (ev.stats or {}).get("user_stop"):
                        stopped = True
                    yield ev
            except GeneratorExit:                          # the reader stopped reading: a stop
                stopped = True
                raise
            finally:
                leaf = self.store.chat(self.chat_id)["active_message_id"]
                new = self.store.message(leaf) if leaf is not None and leaf != m["parent_id"] else None
                saved = new is not None and new["role"] == "user" and new["id"] != m["id"]
                if seen or (stopped and saved):
                    # a new version was written, or I stopped it before its first line: then the new message stays
                    # on the branch, unanswered, like any stopped turn (/resume or resend answers it)
                    self.last_edit.update(changed=saved or bool(seen), answered=bool(seen),
                                          new_id=new["id"] if saved else None)
                else:                                      # the new version failed: keep the old branch
                    self.store.set_active(self.chat_id, before)
                    self.load()
            return
        blocks = None
        rule_notes = []
        if m["role"] == "user":
            p = parse(new_raw)
            story_text = render_for_prompt(p, self.player.name)
            # The same content checks as a new message (turn()): an edit must not get past them. Nothing is changed.
            refusal = self.input_refusal(story_text, [n.text for n in p.side_notes])
            if refusal:
                yield _note(refusal)
                yield Event("done", stats={"edited": None, "refused": True})
                return
            # A side note trying to change the rules or someone's age is never stored (as in turn()).
            rule_notes = [n for n in p.side_notes if n.action in ("add", "ask") and content.pushes_rules(n.text)]
            prompt_text = self.builder.player_message(story_text)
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
            self.last_edit.update(changed=True, answered=True, new_id=new)
            self.load()
            yield Event("done", stats={"edited": message_id, "new_sibling": new})
            return
        gone = self.store.edit_in_place(message_id, new_raw, prompt_text, blocks=blocks)
        if m["role"] == "user":                          # the edited message's own side notes, re-read
            self._reapply_own_notes(m, [n for n in parse(new_raw).side_notes if n not in rule_notes])
            if rule_notes:
                yield _note(content.RULES_NOTE_ANSWER)
        self.last_edit.update(changed=True, answered=True)
        self._queue_summaries(gone)                      # rebuild the summaries the edit made wrong
        # re-extract the replies affected by the edit (this message if it is a reply, or the replies after it)
        targets = [message_id] if m["role"] == "model" else [c["id"] for c in self.store.children(message_id)
                                                             if c["role"] == "model"]
        for t in targets:
            self.store.add_job(self.chat_id, "extract", t)
        self.load()
        yield Event("done", stats={"edited": message_id, "reextract": targets})

    def _reapply_own_notes(self, m, notes):
        """After an older player message was edited: apply the side notes in its new text as they would have been
        applied when it was sent (adds, removals by number, clear), against the notes that were active just before
        it. Only () notes are changed this way; notes from the settings are left as they are, and one-time notes
        were already used by the reply."""
        before = {x["id"] for x in self.store.path(self.chat_id, m["parent_id"])} if m["parent_id"] else set()
        current = self.store.side_notes(self.chat_id, active=before)

        def drop(rows):
            for r in rows:
                if r["origin"] == "message" and r.get("id") is not None:
                    self.store.deactivate_side_note(r["id"], source_message_id=m["id"])

        for n in notes:
            if n.action == "clear":
                drop(current)
                current = []
            elif n.action == "remove_one":
                if len(current) == 1:
                    drop(current)
                    current = []
            elif n.action == "remove":
                idx = {len(current) if i == -1 else i for i in n.indexes}
                gone = [r for k, r in enumerate(current, 1) if k in idx]
                drop(gone)
                current = [r for r in current if r not in gone]
            elif n.action == "add" and not n.once:
                nid = self.store.add_side_note(self.chat_id, n.text, source_message_id=m["id"])
                current.append({"id": nid, "text": n.text, "origin": "message"})

    # ================================================================ message actions (Phase 4)
    def copy(self, message_id):
        """The text of a message: what I typed (player message) or the reply's lines."""
        self._own_message(message_id)
        return self.store.message(message_id)["raw_text"]

    def swipe(self, direction=1, index=None):
        """Move between the versions (sibling replies) of the latest reply: direction +1 / -1, or index (0-based).
        Stops at the first and last version. Returns {"message_id", "index", "count", "text"}."""
        cur = self._latest_reply()
        if cur is None:
            raise ValueError("there is no reply to swipe")
        sibs = [x for x in self.store.siblings(cur["id"]) if x["role"] == "model"]
        i = next(k for k, x in enumerate(sibs) if x["id"] == cur["id"])
        if index is not None:
            if not isinstance(index, int) or not 0 <= index < len(sibs):
                raise ValueError(f"there are {len(sibs)} versions of this reply (0 to {len(sibs) - 1})")
            j = index
        else:
            j = max(0, min(len(sibs) - 1, i + (1 if direction > 0 else -1)))
        target = sibs[j]
        if target["id"] != cur["id"]:
            self.store.set_active(self.chat_id, target["id"])
            self.load()
        return {"message_id": target["id"], "index": j, "count": len(sibs), "text": target["raw_text"]}

    def continue_reply(self, message_id=None):
        """Write more lines at the end of the latest reply on the active branch (yields Events; lines are the new
        ones). Older replies get a clear error. The old text is kept in message_versions; then what was derived
        from the reply is cleared and extracted again, and summaries after it are rebuilt. Never goes over the
        mode's max_lines in total."""
        latest = self._latest_reply()
        if message_id is not None:
            self._own_message(message_id)
        leaf = self.store.chat(self.chat_id)["active_message_id"]
        if latest is None or latest["id"] != leaf or (message_id is not None and message_id != latest["id"]):
            yield Event("error", text="(Only the latest reply can be continued.)")
            return
        if not self.history or self.history[-1].meta.get("ref") != latest["id"]:
            self.load()
        try:
            yield from self.continue_last()
        finally:
            self._sync()
            self._resume()

    def delete_one(self, message_id, confirmed=False):
        """Delete one message (rules: ChatStore.delete_one). Without confirmed=True nothing is deleted: returns
        {"done": False, "needs_confirmation": True, "message_id", "text"}. With it: {"done": True, "trash_root",
        "ids", "active", "summaries"}."""
        self._live(message_id)
        if not confirmed:
            return {"done": False, "needs_confirmation": True, "message_id": message_id,
                    "text": "Delete this message? It goes to the trash and can be restored for 30 days."}
        res = self.store.delete_one(self.chat_id, message_id)
        self._queue_summaries(res["summaries"])
        self.load()
        return {"done": True, **res}

    def delete_after(self, message_id, confirmed=False):
        """Delete this message and everything after it (its whole subtree). Without confirmed=True nothing is deleted
        (same "needs confirmation" result as delete_one)."""
        self._live(message_id)
        if not confirmed:
            return {"done": False, "needs_confirmation": True, "message_id": message_id,
                    "text": "Delete this message and everything after it? It all goes to the trash and can be "
                            "restored for 30 days."}
        res = self.store.delete_after(self.chat_id, message_id)
        self.load()
        return {"done": True, **res}

    delete_from = delete_after          # Phase 3 name

    def trash(self):
        """This chat's trash (ChatStore.trash): one row per deletion, newest first."""
        return self.store.trash(self.chat_id)

    def restore(self, trash_root):
        """Put a deletion back from the trash (ChatStore.restore); rebuild summaries and extract replies as needed."""
        self._own_message(trash_root)
        res = self.store.restore(self.chat_id, trash_root)
        self._queue_summaries(res["summaries"])
        for mid in res["extract"]:
            self.store.add_job(self.chat_id, "extract", mid)
        self.load()
        return res

    def purge_trash(self, older_than_days=30, now=None):
        """Really delete what has been in this chat's trash longer than older_than_days. Returns the count."""
        n = self.store.purge_trash(older_than_days, now=now, chat_id=self.chat_id)
        self.load()
        return n

    def branch_from(self, message_id):
        """On a reply: that reply becomes the active leaf (the next message starts a new branch after it). On a
        player message: the active leaf becomes its parent, so the next thing I type is another version of it.
        Returns the new active message id (None = the start of the chat)."""
        m = self._live(message_id)
        if m["role"] == "model":
            target = m["id"]
        elif m["role"] == "user":
            target = m["parent_id"]
        else:
            raise ValueError("side-note messages are not part of the story, so you cannot branch from them")
        self.store.set_active(self.chat_id, target)
        self.load()
        return target

    def pin_reply(self, message_id, text=None):
        """Pin a reply as a memory: a pinned, hand-made memory whose source is that reply (it follows the branch and
        goes to the trash with the reply). Known by the characters present at that reply plus its speakers.
        text defaults to the reply's first 300 characters. Returns the memory id."""
        m = self._live(message_id)
        if m["role"] != "model":
            raise ValueError("only a reply can be pinned as a memory")
        if text is None:
            parts = []
            for b in m["blocks"] or [b.to_dict() for b in (self._parse_reply(m["raw_text"]) or [])]:
                if b.get("type") == "direction":
                    parts.append(b["text"])
                elif b.get("type") == "speech":
                    parts.append(f'{b["name"]}: "{b["text"]}"')
            text = " ".join(parts) or m["raw_text"]
            text = " ".join(text.split())
            if len(text) > PIN_DEFAULT_CHARS:
                text = text[:PIN_DEFAULT_CHARS].rsplit(" ", 1)[0] + "…"
        text = " ".join(str(text).split())
        if not text:
            raise ValueError("a memory needs some text")
        if len(text) > MAX_PIN_CHARS:
            raise ValueError(f"a memory can be at most {MAX_PIN_CHARS} characters")
        before = {x["id"] for x in self.store.path(self.chat_id, m["parent_id"])} if m["parent_id"] else set()
        st = self.store.state(self.chat_id, active=before)
        if "present" in st:
            present = st["present"]
        else:
            present = self.store.state(self.chat_id, active=before | {m["id"]}).get(
                "present", list(self.story.character_ids))
        speakers = [b.get("character_id") for b in m["blocks"] if b.get("type") == "speech"]
        known = [c for c in dict.fromkeys(list(present) + speakers) if c in self.chars]
        return self.store.add_memory(self.chat_id, text, source_message_id=m["id"], known_by=known, pinned=True,
                                     importance=4)

    def rate(self, message_id, score, note=""):
        """Thumbs up (+1) or down (-1) on a reply, with an optional note; 0 removes the rating. Returns the rating
        row or None."""
        m = self._live(message_id)
        if m["role"] != "model":
            raise ValueError("only replies can be rated")
        if score not in (1, -1, 0) or isinstance(score, bool):
            raise ValueError("a rating is +1 (thumbs up), -1 (thumbs down) or 0 (remove)")
        note = " ".join(str(note or "").split())
        if len(note) > MAX_RATING_NOTE:
            raise ValueError(f"the note can be at most {MAX_RATING_NOTE} characters")
        self.store.set_rating(message_id, score, note)
        return self.store.rating(message_id)

    def resend(self, message_id):
        """Send one of my messages again (yields Events). No reply yet (failed or unfinished): write one. Already
        answered: write a new reply under it, as a new version beside the old ones. If nothing is written, the
        branch I was on stays active."""
        self._own_message(message_id)
        m = self.store.message(message_id)
        if m["deleted_at"] is not None:
            yield Event("error", text="(That message is in the trash. Restore it first.)")
            return
        if m["role"] != "user":
            yield Event("error", text="(Only your story messages can be resent. Side notes are not resent.)")
            return
        if m["meta"].get("opening"):
            yield Event("error", text="(The opening cannot be resent.)")
            return
        before = self.store.chat(self.chat_id)["active_message_id"]
        self.store.set_active(self.chat_id, m["id"])
        self.load()
        self._begin_turn()
        seen = []
        try:
            yield from self._relay(self._story_reply(m["prompt_text"],
                                                     {**_meta_defaults(m["meta"]), "user_ref": m["id"]}), seen)
        finally:
            if not seen:
                self.store.set_active(self.chat_id, before)
                self.load()
            self._sync()
            self._resume()

    def auto_progress(self):
        """Let the story move on without my input (yields Events). The caller checks the account's auto_progress
        setting. Saves an automatic step (a player-side message with meta {"auto": true, "player": false} and no
        text of mine) and writes one reply; the usual line checks apply (never writing my character). It can be
        regenerated, deleted and so on like any exchange."""
        try:
            self._begin_turn()
            newest = safety.neutralise(AUTO_PROMPT.format(player=self.player.name))
            meta = {"once": list(self.once_notes), "cut_off": False, "extra": []}
            ref = self.store.add_message(self.chat_id, self._story_parent(), "user", "", prompt_text=newest,
                                         meta={**meta, "auto": True, "player": False})
            self._carry_present(ref)
            yield from self._story_reply(newest, {**meta, "user_ref": ref})
        finally:
            self._sync()
            self._resume()

    # ================================================================ settings and user notes
    def settings(self):
        """This chat's settings, merged over the defaults (ChatStore.chat_settings)."""
        return self.store.chat_settings(self.chat_id)

    def set_settings(self, **changes):
        """Change chat settings (checked; all or nothing). Length, depth and writing style apply from the next reply.
        Returns the merged settings."""
        if changes.get("writing_style_text") and self.minors_present() and \
                safety.sexual_or_romantic(changes["writing_style_text"], ignore_negated=True):
            raise ValueError("someone in this story is under 18, so the writing style cannot ask for romantic or "
                             "sexual content")
        new = self.store.set_chat_settings(self.chat_id, **changes)
        self._apply_settings(new)
        return new

    def notes(self):
        """Every active note on this branch, from () side notes and from the settings, numbered as the engine
        numbers them (the number "(remove note 2)" uses): [{"number", "id", "text", "origin"}]."""
        return [{"number": i, "id": r["id"], "text": r["text"], "origin": r["origin"]}
                for i, r in enumerate(self.store.side_notes(self.chat_id), 1)]

    def _note_text(self, text):
        text = " ".join(str(text or "").split())
        if not text:
            raise ValueError("a note needs some text")
        if len(text) > MAX_NOTE_CHARS:
            raise ValueError(f"a note can be at most {MAX_NOTE_CHARS} characters")
        if self.minors_present() and safety.sexual_or_romantic(text, ignore_negated=True):
            raise ValueError(safety.MINOR_REFUSAL.strip("()"))
        return text

    def _visible_note(self, note_id):
        n = self.store.side_note(note_id)
        if not n or n["chat_id"] != self.chat_id:
            raise KeyError(f"note {note_id} is not in this chat")
        if note_id not in {r["id"] for r in self.store.side_notes(self.chat_id)}:
            raise KeyError(f"note {note_id} is not active on this branch")
        return n

    def add_user_note(self, text):
        """Add a standing note from the settings (applies on every branch, like a () side note). Returns its id."""
        text = self._note_text(text)
        nid = self.store.add_side_note(self.chat_id, text, origin="settings")
        self.fresh_notes.add(text)
        self._refresh()
        return nid

    def edit_note(self, note_id, text):
        """Change the text of a note (from either place)."""
        self._visible_note(note_id)
        text = self._note_text(text)
        self.store.edit_side_note(note_id, text)
        self.fresh_notes.add(text)
        self._refresh()

    def remove_note(self, note_id):
        """Remove a note. A () side note is removed on this branch (as "(remove note N)" does); a note from the
        settings is switched off everywhere."""
        n = self._visible_note(note_id)
        if n["origin"] == "settings":
            self.store.set_side_note_active(note_id, False)
        else:
            source = self._last_user_message() or self.store.chat(self.chat_id)["active_message_id"]
            self.store.deactivate_side_note(note_id, source_message_id=source)
            if source is not None:                       # not from that message's text: an edit of it keeps this
                m = self.store.message(source)
                ui = m["meta"].get("notes_ui") if isinstance(m["meta"].get("notes_ui"), dict) else {}
                ui = {**ui, "removed": list(ui.get("removed") or []) + [note_id]}
                self.store.update_message(source, meta={**m["meta"], "notes_ui": ui})
        self._refresh()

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
                          player_name=self.player.name, minors_present=self.minors_present(),
                          extras=self.builder.extras(), real_people=getattr(self, "real_people", ()))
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


class _Prewarm:
    """One prepared trim (improvement 2): the plan, the background thread and its open request."""

    def __init__(self, plan):
        self.plan = plan
        self.cancel = threading.Event()
        self.thread = None
        self.status = "waiting"
        self.result = None
        self.prefix = None
        self.seconds = None
        self.timings = None
        self._resp = None
        self._lock = threading.Lock()

    def opened(self, resp):
        with self._lock:
            self._resp = resp
            if self.cancel.is_set():
                _close(resp)

    def stop(self, join_s=0.5):
        self.cancel.set()
        with self._lock:
            if self._resp is not None:
                _close(self._resp)       # the server cancels the task when the connection closes
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(join_s)


def _close(resp):
    try:
        resp.close()
    except Exception:
        pass


_STOP = set("""a an and are as at be been but by can could did do does for from had has have he her here him his how
i if in is it its just me my no not now of on or our she so some than that the their them then there they this to
us was we were what when where which who whom whose why will with would yes you your also again still very
remember tell know""".split())


def _content_words(text):
    """Lower-case content words with simple endings removed (arms -> arm, named -> nam, name -> nam)."""
    out = set()
    for w in re.findall(r"[a-z][a-z'-]{2,}", (text or "").lower()):
        w = w.strip("'-")
        if w.endswith("'s"):
            w = w[:-2]
        if len(w) < 3 or w in _STOP:
            continue
        for suf in ("ing", "ed", "es", "s"):
            if w.endswith(suf) and len(w) - len(suf) >= 3:
                w = w[:-len(suf)]
                break
        if len(w) > 3 and w.endswith("e"):
            w = w[:-1]
        out.add(w)
    return out


def _meta_defaults(meta):
    return {"once": meta.get("once", []), "cut_off": meta.get("cut_off", False), "extra": meta.get("extra", [])}
