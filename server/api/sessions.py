"""Open chat sessions for the API, one per chat, each behind its own lock. Owner: STREAM (written by the designer;
CHATS and STREAM both use it, only STREAM edits it).

It reuses the command line's App (server/chat_cli.py) so chats are opened exactly as the CLI opens them:
- api.core is a chat_cli.App: db, store, lib (play loader), playable(), check_scenario(), context(), open_session()
- before every use, the account settings (only the 18+ flag is read by the engine) and the chat's definitions are read
  again from disk (chat_cli.load_account / load_definitions), as the CLI does before every line I type. So a library
  edit, an age change or `python -m server.library.admin adult ...` applies from the next reply. The phone can never
  set the 18+ flag: nothing here writes settings.json.

    with api.sessions.use(chat_id) as sess:      # 409 chat_busy if a reply is being written in this chat
        sess.swipe(1)

The stream worker holds the same lock for the whole time a reply is written (use(chat_id, wait=None)).

Routes (wait is a number) are also refused with 409 chat_busy while a reply for that chat is QUEUED (the worker takes
the lock only when it starts it), so nothing changes what a queued reply will act on (API.md, 409 chat_busy).

The background job runner starts only after the model is first ready (run.py), so a session opened earlier was made
without it. Every use() and create() gives the session the current runner (api.core.runner), so its replies pause the
background jobs as they should.
"""
import contextlib
import threading
from collections import OrderedDict

from .. import chat_cli
from ..engine.models import DefinitionError, NotPlayable
from .http import ApiError


class SessionPool:
    def __init__(self, api, max_cached=8):
        self.api = api
        self.max_cached = max(1, int(max_cached))
        self._sessions = OrderedDict()           # chat_id -> PersistentSession (most recently used last)
        self._locks = {}                         # chat_id -> RLock
        self._guard = threading.Lock()

    # ------------------------------------------------------------------ the CLI App duck-typing used by chat_cli
    @property
    def userdata(self):
        return self.api.userdata

    @property
    def lib(self):
        return self.api.core.lib

    @property
    def defs(self):
        return self.api.core.defs

    # ------------------------------------------------------------------ locks
    def lock(self, chat_id):
        with self._guard:
            lk = self._locks.get(chat_id)
            if lk is None:
                lk = self._locks[chat_id] = threading.RLock()
            return lk

    def _exists(self, chat_id):
        if self.api.store.chat(chat_id) is None:
            raise ApiError(404, "chat_not_found", f"Chat {chat_id} does not exist.")

    @contextlib.contextmanager
    def use(self, chat_id, *, wait=2.0):
        """Lock the chat, open (or reuse) its session, refresh settings and definitions, and yield it.
        wait: seconds to wait for the lock (None = wait as long as needed; the stream worker uses that).
        Raises ApiError 404 chat_not_found, 409 chat_busy, 409 not_playable."""
        self._exists(chat_id)
        lk = self.lock(chat_id)
        got = lk.acquire() if wait is None else lk.acquire(timeout=wait)
        if not got:
            raise ApiError(409, "chat_busy", "A reply is being written in this chat. Wait for it or stop it first.",
                           {"chat_id": chat_id})
        try:
            if wait is not None and self._reply_waiting(chat_id):
                raise ApiError(409, "chat_busy", "A reply is queued or being written in this chat. Wait for it or "
                                                 "stop it first.", {"chat_id": chat_id})
            sess = self._open(chat_id)
            self._give_runner(sess)
            chat_cli.load_account(self, sess)          # only adult_confirmed is used, and only from settings.json
            chat_cli.load_definitions(self, sess)      # library edits apply from the next reply
            yield sess
        finally:
            lk.release()

    def _reply_waiting(self, chat_id):
        streams = getattr(self.api, "streams", None)
        if streams is None:
            return False
        try:
            return streams.active_for_chat(chat_id) is not None
        except Exception:
            return False

    def _give_runner(self, sess):
        """The job runner as it is now (None until the model was first ready, run.py)."""
        runner = getattr(self.api.core, "runner", None)
        if getattr(sess, "runner", None) is not runner:
            sess.runner = runner

    def _open(self, chat_id):
        with self._guard:
            sess = self._sessions.get(chat_id)
            if sess is not None:
                self._sessions.move_to_end(chat_id)
                return sess
        try:
            sess = self.api.core.open_session(chat_id=chat_id)
        except KeyError:
            raise ApiError(404, "chat_not_found", f"Chat {chat_id} does not exist.") from None
        except NotPlayable as e:
            raise ApiError(409, "not_playable", str(e)) from None
        except (DefinitionError, OSError, ValueError) as e:
            raise ApiError(409, "not_playable", f"This chat's story, characters or persona could not be loaded "
                                                f"({e.__class__.__name__}). Fix them in the library.") from None
        with self._guard:
            self._sessions[chat_id] = sess
            self._sessions.move_to_end(chat_id)
            evict = []
            for old_id in list(self._sessions)[:-1]:
                if len(self._sessions) - len(evict) <= self.max_cached:
                    break
                lk = self._locks.get(old_id)
                if lk is not None and not lk.acquire(blocking=False):
                    continue                       # in use right now: keep it
                try:
                    evict.append(self._sessions.pop(old_id))
                finally:
                    if lk is not None:
                        lk.release()
        for old in evict:
            try:
                old._cancel_prewarm()
            except Exception:
                pass
        return sess

    # ------------------------------------------------------------------ new chats
    def create(self, story_id, persona_id, scenario_id=None):
        """Start a new chat (no model call: the opening is the starting scenario's text). Returns the chat id.
        Refuses drafts, archived titles and unknown scenarios like the CLI does."""
        core = self.api.core
        try:
            st = core.playable("story", story_id)
            for c in st.character_ids:
                core.playable("character", c)
            core.playable("persona", persona_id)
            core.check_scenario(st, scenario_id)
        except FileNotFoundError:
            raise ApiError(404, "not_found", "That story, character or persona does not exist.") from None
        except NotPlayable as e:
            raise ApiError(409, "not_playable", str(e)) from None
        core.settings = chat_cli.account.load_settings(self.userdata)    # fresh chat_defaults for the new chat
        sess = core.open_session(None, story_id, persona_id, scenario_id)
        self._give_runner(sess)
        with self._guard:
            self._sessions[sess.chat_id] = sess
        return sess.chat_id

    # ------------------------------------------------------------------ housekeeping
    def forget(self, chat_id):
        """Drop a cached session (after the chat was deleted, or to force a fresh load)."""
        with self._guard:
            sess = self._sessions.pop(chat_id, None)
        if sess is not None:
            try:
                sess._cancel_prewarm()
            except Exception:
                pass
        self.api.core.defs.pop(chat_id, None)

    def cancel_prewarms(self, except_chat_id=None):
        """Stop prepared-trim prewarms of other chats (they would use the chat slot while another chat's reply is
        being written). Called by the stream worker before each reply."""
        with self._guard:
            items = list(self._sessions.items())
        for cid, s in items:
            if cid != except_chat_id:
                try:
                    s._cancel_prewarm()
                except Exception:
                    pass

    def context(self, chat_id):
        """{story, chars, player} for the background job runner (chat_cli.App.context)."""
        return self.api.core.context(chat_id)

    def cached(self, chat_id):
        with self._guard:
            return self._sessions.get(chat_id)
