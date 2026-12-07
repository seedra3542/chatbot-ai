"""Background jobs (memory extraction, summaries) on the background slot. Chat always has priority:
pause() cancels the running job at once (it closes the open request, even while the server is still reading the
prompt) and the job goes back to 'pending' without counting as a failure; resume() lets the worker continue.
Jobs live in the jobs table, so they survive a crash (recover_jobs on start)."""
import hashlib
import json
import threading
import time
import traceback

from ..engine.llm import LLMError
from . import extract
from .summary import summarise

BACKOFF = (2, 5, 15, 30, 60)   # seconds to wait after a connection error, growing


class JobRunner:
    def __init__(self, store, llm, cfg, context_for_chat, max_attempts=3, log=None):
        """context_for_chat(chat_id) -> dict(chars, player, story) for the chat's definitions."""
        self.store = store
        self.llm = llm
        self.cfg = cfg
        self.ctx = context_for_chat
        self.max_attempts = max_attempts
        self.log = log or (lambda *a: None)
        self._paused = threading.Event()
        self._cancel = threading.Event()
        self._stop = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._resp = None
        self._resp_lock = threading.Lock()
        self._errors_in_a_row = 0
        self.thread = None
        self.store.recover_jobs()

    # ------------------------------------------------------------------ control
    def start(self):
        self.thread = threading.Thread(target=self._loop, name="mimir-jobs", daemon=True)
        self.thread.start()

    def stop(self):
        self._stop.set()
        self._abort()
        if self.thread:
            self.thread.join(10)

    def pause(self):
        """Called when the player sends a message: stop background work now."""
        self._paused.set()
        self._abort()
        self._idle.wait(5)

    def resume(self):
        self._cancel.clear()
        self._paused.clear()

    def _abort(self):
        self._cancel.set()
        with self._resp_lock:
            if self._resp is not None:
                try:
                    self._resp.close()          # the reading thread fails at once; the server cancels the task
                except Exception:
                    pass

    def wait_idle(self, timeout=600):
        """Wait until no job is pending or running (used by tests and before backups)."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            if not self.store.jobs(status="pending") and not self.store.jobs(status="running") and self._idle.is_set():
                return True
            time.sleep(0.2)
        return False

    # ------------------------------------------------------------------ loop
    def _loop(self):
        while not self._stop.is_set():
            if self._paused.is_set():
                time.sleep(0.05)
                continue
            try:
                job = self.store.next_job()
            except Exception as e:                       # e.g. database busy: never let the worker thread die
                self.log(f"next_job error: {e}")
                time.sleep(1)
                continue
            if not job:
                time.sleep(0.2)
                continue
            self._idle.clear()
            try:
                if self._paused.is_set() or self._cancel.is_set():
                    raise _Cancelled()                   # paused while claiming: give it back untouched
                self._run(job)
                self._errors_in_a_row = 0
            except _Cancelled:
                self.store.requeue_job(job["id"])        # chat took priority: try again later
                self.log(f"job {job['id']} paused for chat")
            except LLMError as e:
                if self._cancel.is_set():
                    self.store.requeue_job(job["id"])
                elif e.fatal:
                    self._fail(job, e)
                else:                                    # server down or restarting: wait, do not use an attempt
                    self.store.requeue_job(job["id"])
                    wait = BACKOFF[min(self._errors_in_a_row, len(BACKOFF) - 1)]
                    self._errors_in_a_row += 1
                    self.log(f"job {job['id']}: model server unavailable ({e}); retry in {wait}s")
                    self._stop.wait(wait)
            except Exception as e:
                if self._cancel.is_set():
                    self.store.requeue_job(job["id"])
                else:
                    self._fail(job, e)
            finally:
                self._idle.set()

    def _fail(self, job, e):
        status = "failed" if job["attempts"] + 1 >= self.max_attempts else "pending"
        self.store.finish_job(job["id"], status, f"{type(e).__name__}: {e}"[:500])
        self.log(f"job {job['id']} error: {e}\n{traceback.format_exc()}")

    def _generate(self, prompt, n_predict, json_schema=None):
        if self._cancel.is_set():
            raise _Cancelled()
        out, final = [], None

        def opened(resp):
            with self._resp_lock:
                self._resp = resp
            if self._cancel.is_set():
                resp.close()

        gen = self.llm.stream(prompt, slot=self.cfg["server"]["background_slot"], n_predict=n_predict,
                              sampling={"temperature": 0.2, "top_p": 0.9, "min_p": 0.05}, json_schema=json_schema,
                              on_open=opened)
        try:
            for piece, fin in gen:
                if self._cancel.is_set():
                    raise _Cancelled()
                out.append(piece)
                if fin is not None:
                    final = fin
                    break
        except (OSError, ValueError, AttributeError) as e:  # the connection was closed by pause()
            if self._cancel.is_set():
                raise _Cancelled() from e
            raise LLMError(f"background stream failed: {e}") from e
        finally:
            with self._resp_lock:
                self._resp = None
            gen.close()                                   # closing the stream cancels the server task
        if self._cancel.is_set():
            raise _Cancelled()
        if final is None:
            raise LLMError("background stream ended early")
        return "".join(out), final

    def _run(self, job):
        t0 = time.perf_counter()
        if job["type"] == "extract":
            self._extract(job)
        elif job["type"] == "summary":
            self._summary(job)
        else:
            raise ValueError(f"unknown job type {job['type']}")
        self.store.finish_job(job["id"], "done", self.store.db.one("SELECT error FROM jobs WHERE id=?",
                                                                   (job["id"],))[0])
        self.log(f"job {job['id']} {job['type']} done in {time.perf_counter() - t0:.1f}s")

    # ------------------------------------------------------------------ extraction
    def _fingerprint(self, *ids):
        """Changes when any of these messages is edited, deleted, put in the trash, restored or moved to another
        parent (results built from the old text or the old branch are thrown away)."""
        h = hashlib.sha1()
        for i in ids:
            m = self.store.message(i)
            h.update(json.dumps([i, m and m["raw_text"], m and m["prompt_text"], m and m["parent_id"],
                                 m and m["deleted_at"]]).encode())
        return h.hexdigest()

    def _extract(self, job):
        chat_id, mid = job["chat_id"], job["message_id"]
        msg = self.store.message(mid)
        if msg is None or msg["role"] != "model" or msg["status"] != "complete" or msg["deleted_at"] is not None:
            return          # deleted (restore() queues it again if it was never extracted), or not a finished reply
        user = self.store.message(msg["parent_id"])
        c = self.ctx(chat_id)
        chars, player, story = c["chars"], c["player"], c["story"]
        text_keys, list_keys = extract.panel_keys_of(story)
        labels = {f["key"]: f.get("label") or f["key"] for f in story.panel_fields if isinstance(f, dict)
                  and f.get("key")}
        imp = self.cfg.get("improvements") or {}
        filter_on = bool(imp.get("extract_filter", False))
        # The stricter fact rule in the prompt is a separate switch (default: on with the filter). Measured in Phase 4:
        # with earlier memories in the prompt it made the model skip a real fact (the allergy) 3 times in 10.
        strict = filter_on and bool(imp.get("extract_strict_prompt", True))
        before = self._fingerprint(mid, user["id"])
        active_before = {m["id"] for m in self.store.path(chat_id, user["id"])}
        state = self.store.state(chat_id, active=active_before)
        lists = extract.list_values(story, state)
        prev_rels = {(r["from_id"], r["to_id"]): r for r in self.store.relationships(chat_id, active=active_before)}
        # "everyone left" is an empty list, which is different from "never recorded" (use the story's cast)
        present_before = state["present"] if "present" in state else list(story.character_ids)
        player_text = user["prompt_text"].split("\n", 1)[-1]
        reply_text = "\n".join(l for l in msg["raw_text"].splitlines() if l.strip() and not l.startswith("("))
        speakers = {b["character_id"] for b in msg["blocks"] if b.get("type") == "speech" and b.get("character_id")
                    and b.get("character_id") in chars}
        live = {x["id"] for x in self.store.memories(chat_id, active=active_before)}
        cand = self.store.search_memories(chat_id, player_text + "\n" + reply_text, limit=12, only_ids=live)
        prompt = extract.build_prompt(chars=chars, player=player, present_ids=present_before, state=state,
                                      candidates=cand, player_text=player_text, reply_text=reply_text,
                                      panel_keys=text_keys, list_keys=list_keys, lists=lists, strict=strict,
                                      labels=labels, relations=prev_rels)
        names = [ch.short_name for ch in chars.values()] + [player.name]
        raw, final = self._generate(prompt, 900, json_schema=extract.schema(
            names, list_keys=list_keys, cast_names=[ch.short_name for ch in chars.values()],
            min_relationships=len([i for i in present_before if i in chars])))
        result, rejected = extract.validate(raw, chars=chars, player=player, present_before=present_before,
                                            reply_speakers=speakers, candidates=cand, panel_keys=text_keys,
                                            list_keys=list_keys, lists=lists, prev_rels=prev_rels,
                                            filter_trivia=filter_on, story_minor=bool(getattr(story, "childlike",
                                                                                            False)),
                                            evidence={"player": player_text, "blocks": msg["blocks"]})
        if self._fingerprint(mid, user["id"]) != before:
            self.log(f"job {job['id']}: message changed while extracting; result dropped")
            return                                          # an edit queued a fresh job for the new text
        extract.apply(self.store, chat_id, mid, result, panel_keys=text_keys + list_keys)
        info = {"rejected": rejected, "timings": {k: final.get("timings", {}).get(k)
                                                  for k in ("prompt_n", "cache_n", "predicted_n", "prompt_ms",
                                                            "predicted_ms")}}
        with self.store.db.transaction() as conn:
            conn.execute("UPDATE jobs SET error=? WHERE id=?", (json.dumps(info)[:2000], job["id"]))

    # ------------------------------------------------------------------ summaries
    def _summary(self, job):
        chat_id, upto = job["chat_id"], job["message_id"]
        m = self.store.message(upto)
        if m is None or m["deleted_at"] is not None:
            return
        c = self.ctx(chat_id)
        path = self.store.path(chat_id, upto)
        on_path = {m["id"] for m in path}
        prev = None
        for s in self.store.db.query("SELECT * FROM summaries WHERE chat_id=? ORDER BY up_to_message_id DESC",
                                     (chat_id,)):
            if s["up_to_message_id"] in on_path and s["up_to_message_id"] < upto:
                prev = dict(s)
                break
        start = 0
        if prev:
            start = next(i for i, m in enumerate(path) if m["id"] == prev["up_to_message_id"]) + 1
        new_msgs = [m for m in path[start:] if m["role"] in ("user", "model")]
        before = self._fingerprint(*[m["id"] for m in path])
        prompt = summarise(prev["text"] if prev else "", new_msgs, c["chars"], c["player"])
        text, _ = self._generate(prompt, 600)
        # A delete, restore, edit or branch change while the summary was written makes it wrong: the path to its
        # end point is checked again (a restored exchange changes the path without changing these messages)
        if self._fingerprint(*[m["id"] for m in path]) != before or \
                [m["id"] for m in self.store.path(chat_id, upto)] != [m["id"] for m in path]:
            self.log(f"job {job['id']}: messages changed while summarising; result dropped")
            if upto in self.store.active_ids(chat_id):       # still needed: write it again from the new path
                self.store.add_job(chat_id, "summary", upto)
            return
        self.store.add_summary(chat_id, upto, text.strip())


class _Cancelled(Exception):
    pass
