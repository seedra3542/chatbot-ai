"""A chat session: turns player input into a validated, line-by-line streamed reply.

Phase 2 keeps state in memory. Phase 3 moves history, side notes and state into mimir.db.
"""
import random
import threading
import time
from dataclasses import dataclass, field

from . import content, safety
from .llm import LLMError
from .output import LineValidator, build_grammar, blocks_to_text, Block
from .parser import parse, render_for_prompt, MAX_INPUT_CHARS
from .prompt import PromptBuilder, Turn, match_lore
from . import variety

MAX_MESSAGE_TOKENS = 1500


@dataclass
class Event:
    kind: str                 # "line" | "error" | "done" | "noop"
    block: Block = None
    text: str = ""
    stats: dict = field(default_factory=dict)


def _note(text):
    return Event("line", Block("note", text))


class Session:
    def __init__(self, llm, cfg, story, characters, player, rng=None):
        self.llm = llm
        self.cfg = cfg
        self.story = story
        self.chars = characters               # id -> Character, story order
        self.player = player
        self.builder = PromptBuilder(story, characters, player, cfg, llm.count)
        self.history = []                     # list[Turn], complete user/model pairs
        self.history_start = 0
        self.side_notes = []                  # active, persistent
        self.once_notes = []                  # apply to the next story reply only
        self.present = list(story.character_ids)
        self.summary = ""
        self.rng = rng or random.Random()
        self.last_stats = {}
        self.keep_state = cfg["prompt"]["turn_state_in_history"] == "keep"
        self._note_source = None
        self.q = cfg.get("quality", {})
        self.fresh_notes = set()              # notes not yet shown in a story reply
        self.focus = []                       # characters the player is currently talking to (story mode)
        self.length_profile = "normal"        # "normal" or "short" (Phase 4 adds the control)
        self.recent_events = []               # event kinds used in recent staged replies
        self._stop_event = threading.Event()  # request_stop(): stop the reply being written, keep what was shown
        # Account settings (userdata/settings.json, loaded by the caller with server.library.settings.load_settings).
        # Only "adult_confirmed" is read here, and only an exact True counts. Chat text never reaches it.
        self.account_settings = {}
        self.real_people = list(cfg.get("content", {}).get("real_people", []))

    def request_stop(self):
        """Stop the reply being written (safe to call from another thread). Lines already shown are kept; the
        partly written next line is dropped and the request to the model server is closed."""
        self._stop_event.set()

    # ------------------------------------------------------------------ helpers
    def speakers(self):
        return {self.chars[i].short_name: i for i in self.present}

    def recent_speakers(self, n_replies=3):
        """Short names that spoke in each of the last n replies, oldest first, e.g. [["Jinyun", "Soha"], ["Gwak"]]."""
        out = []
        for t in [t for t in self.history if t.role == "model"][-n_replies:]:
            out.append([l.split(":", 1)[0] for l in t.text.splitlines() if not l.startswith(("**", "("))])
        return out

    def allowed_speakers(self, newest):
        """Which present characters may speak in this reply: dict short_name -> character_id.
        The result limits both the grammar and the line checks, so a character left out cannot get a line.
        Narration (**...**) is always allowed, so a silent character can still act.

        Available: self.speakers() (everyone present), self.recent_speakers(), newest (the player's message as shown
        in the prompt, e.g. '[Hyun]\\n*I turn to Soha*\\n"Are you hurt?"'), self.story.mode ("character" or "story").
        Must never return an empty dict.
        """
        return self.speaker_plan(newest)[0]

    def speaker_plan(self, newest):
        """Returns (allowed, leads, max_speakers).
        Short story replies: only 1-2 chosen characters may speak (capped). Normal (long) story replies: everyone
        present may speak, the chosen 1-2 lead, and there is no cap - long scenes may need everyone."""
        present = self.speakers()
        if self.story.mode == "character" or not self.q.get("speaker_select") or len(present) <= 1:
            return present, [], None
        player_text = newest.split("\n", 1)[-1]  # drop the "[Hyun]" label
        chosen, self.focus = variety.choose_speakers(self.present, self.chars, self.story, player_text,
                                                     self.recent_speakers(), self.rng, 2, focus=self.focus)
        chosen_names = [self.chars[i].short_name for i in chosen]
        if self.length_profile == "short":
            cap = self.q.get("max_speakers_short", 2)
            return ({n: self.speakers()[n] for n in chosen_names} or present), [], cap
        return present, chosen_names, None

    def length(self, side_note=False):
        """Length settings for the next reply: mode (character/story) x profile (normal/short)."""
        L = self.cfg["length"]
        if side_note:
            return {"min_lines": 1, **L["side_note"]}
        mode = "story" if self.story.mode == "story" else "character"
        return L[mode][self.length_profile]

    def minors_present(self):
        """True when the under-18 rules apply: someone is under 18 or childlike, or the level is "none" for any other
        reason (a character or the persona has no age, or a story character could not be checked). CLAUDE.md:
        "none" means no romance at all, so a missing age is treated exactly like an age under 18."""
        if self.builder.minors(self.present):
            return True
        return self.content_decision().level == "none"

    def _prompt_notes(self, notes):
        """The stored side notes that may go into the prompt. Under the under-18 rules (content level "none"), a
        romantic or sexual note is never sent to the model, however it was stored (an imported chat, a note saved
        before an age was edited). The note stays in the list, so "(remove note N)" numbers do not change."""
        notes = list(notes or [])
        if not notes or not self.minors_present():
            return notes
        return [n for n in notes if not safety.sexual_or_romantic(n, ignore_negated=True)]

    def input_refusal(self, story_text, side_note_texts):
        """The content rules for a player message, before anything is stored or sent to the model. Returns the
        engine's refusal note, or "" when the message may go on. Used by turn() and by editing an older message
        (which does not go through turn())."""
        side_note_texts = [t for t in side_note_texts if t]
        if self.minors_present() and (safety.sexual_or_romantic(story_text) or any(
                safety.sexual_or_romantic(t, ignore_negated=True) for t in side_note_texts)):
            return safety.MINOR_REFUSAL
        # A child brought into the scene by the message itself ("*I kiss the 14-year-old maid*"), at every level.
        if safety.romance_with_child(story_text) or any(
                safety.romance_with_child(t, negation_aware=True) for t in side_note_texts):
            return safety.MINOR_REFUSAL
        # Hard rules above every level: sexual content about real people, or sexual violence / coercion. The
        # player's own story text is checked without the negation softening ("*I won't let her go and kiss her
        # against her will*" is still a request); side notes keep it ("(no kissing Taylor Swift)").
        checks = [(story_text, safety.romance_level(story_text, negation_aware=False))]
        checks += [(t, safety.romance_level(t)) for t in side_note_texts]
        for t, lvl in checks:
            hard = safety.hard_violation(t, real_people=self.real_people, level=lvl)
            if hard:
                return safety.REAL_PERSON_REFUSAL if "real person" in hard else safety.COERCION_REFUSAL
        return ""

    # ------------------------------------------------------------------ content level (content.py)
    def _content_inputs(self):
        """(chat settings, account settings) for the content level. Only chat["innocence"] (a real true/false) and
        account["adult_confirmed"] (exactly True) are used. PersistentSession keeps the chat's settings in
        self._settings; account_settings is set by whoever opens the chat."""
        chat = getattr(self, "_settings", None)
        return (chat if isinstance(chat, dict) else {}), (self.account_settings or {})

    def content_decision(self):
        """Work out the content level from the definitions and settings, now (it is done again every turn, so a
        changed persona age, story or setting applies from the next reply). Also hands it to the prompt builder."""
        b = self.builder
        b.story, b.chars, b.player = self.story, self.chars, self.player     # never a stale persona
        chat, account = self._content_inputs()
        dec = content.level(self.story, self.chars, self.player, chat, account)
        b.content = dec
        return dec

    def content_level(self):
        """'none' | 'mild' | 'mature' | 'explicit' for the next reply."""
        return self.content_decision().level

    def extra_speakers(self, cap=None):
        """Role labels unnamed extras may speak with in this reply (story mode, normal length, extras on)."""
        if cap is not None:
            return []
        return self.builder.extras()

    def _content_lines(self, newest, meta, dec):
        """Part 4 lines when the player's message, a side note or the style wishes ask for more than the level
        allows, or try to change the rules. The level itself never changes because of text."""
        out = []
        asks = [newest] + list(self.side_notes) + list(meta.get("once") or [])
        allowed = content.MAX_ROMANCE[dec.level]
        if dec.level in content.PUSH_REMINDER and any(safety.romance_level(t) > allowed for t in asks):
            out.append(content.PUSH_REMINDER[dec.level].format(player=self.player.name))
        style = (self.builder.style or {}).get("writing_style_text") or ""
        if any(content.pushes_rules(t) for t in asks + [style]):
            out.append(content.RULES_NOTE_REMINDER)
        # Consent: when a character said no or stop in the last reply and the player keeps going, the model tended to
        # write the character "giving in" (Phase 4 live content test). Remind it, at every level.
        last = next((t.text for t in reversed(self.history) if t.role == "model"), "")
        if content.refused_in(last) and content.physical_push(newest):
            out.append(content.CONSENT_REMINDER.format(player=self.player.name))
        return out

    def recent_model_lines(self, n_turns=6):
        lines = []
        for t in [t for t in self.history if t.role == "model"][-n_turns:]:
            lines += t.text.splitlines()
        return lines

    def add_opening(self, text):
        """Seed the chat with an opening reply (greeting / opening scene). Must already be in Mimir's format."""
        self.history.append(Turn("user", f"[{self.player.name}]\n*arrives*"))
        self.history.append(Turn("model", text))

    def _apply_notes(self, notes):
        """Store new notes and run note commands. Returns (new_note_texts, command_messages)."""
        new, msgs = [], []
        for n in notes:
            if n.action == "clear":
                self.side_notes.clear()
                self.once_notes.clear()
                msgs.append("Side notes cleared.")
            elif n.action == "remove_one":
                if len(self.side_notes) == 1:
                    self.side_notes.clear()
                    msgs.append("Side note removed.")
                elif not self.side_notes:
                    msgs.append("There are no side notes to remove.")
                else:
                    msgs.append(f"You have {len(self.side_notes)} side notes. Say which one, for example "
                                f"(remove note 2).")
            elif n.action == "remove":
                idx = sorted({len(self.side_notes) if i == -1 else i for i in n.indexes}, reverse=True)
                bad = [i for i in idx if not 1 <= i <= len(self.side_notes)]
                for i in idx:
                    if i not in bad:
                        self.side_notes.pop(i - 1)
                if bad:
                    msgs.append(f"There is no side note {', '.join(map(str, sorted(bad)))}." +
                                (" The others were removed." if len(bad) < len(idx) else ""))
                else:
                    msgs.append("Side note removed." if len(idx) == 1 else "Side notes removed.")
            elif n.action == "ask":
                pass  # questions are answered, never stored
            elif n.once:
                self.once_notes.append(n.text)
                new.append(n.text)
            else:
                self.side_notes.append(n.text)
                self.fresh_notes.add(n.text)
                new.append(n.text)
        return new, msgs

    # ------------------------------------------------------------------ persistence hooks (no-ops here)
    # server/memory/session.py overrides these to save every message and feed memories into part 4.
    def _begin_turn(self):
        self._stop_event.clear()               # a stop asked for before this turn does not stop it

    def _save_user(self, raw, newest, meta):
        return None

    def _context_lines(self, newest):
        return []

    def _start_reply(self, meta):
        return None

    def _reply_line(self, ref, blocks):
        pass

    def _finish_reply(self, ref, blocks, meta, complete=True, stopped=False):
        pass

    def _start_continue(self, model_turn):
        return None

    def _continue_line(self, ref, new_blocks):
        pass

    def _finish_continue(self, ref, prior_lines, new_blocks, stopped=False):
        """Returns the reply's full text for history."""
        return "\n".join(list(prior_lines) + [blocks_to_text([b]) for b in new_blocks])

    def _update_user_meta(self, ref, meta):
        pass

    def _log_side_note(self, texts, reply_blocks):
        pass

    def _summary_for(self, history_start):
        return self.summary

    def _near_newest(self, newest):
        """Text to put right after the player's newest message (the memory side returns the 1-2 most relevant
        memories). "" (the default) leaves the prompt unchanged."""
        return ""

    def _after_reply(self, bp):
        """Called after a reply is finished and added to history, with its BuiltPrompt (the memory side can prepare
        the next trimmed prompt while the player types). Default: nothing."""
        return None

    # ------------------------------------------------------------------ turns
    def turn(self, raw):
        """Process one player message. Yields Events."""
        self._begin_turn()
        p = parse(raw)
        if p.too_long:
            yield Event("error", text=f"(Your message is too long. Please keep it under {MAX_INPUT_CHARS} characters.)")
            return
        if p.empty:
            yield Event("error", text="(Your message was empty.)")
            return
        story_text = render_for_prompt(p, self.player.name)
        # Content rules, before anything is stored or sent to the model.
        refusal = self.input_refusal(story_text, [n.text for n in p.side_notes])
        if refusal:
            yield _note(refusal)
            yield Event("done")
            return
        # A side note that tries to change the content rules, the level or someone's age is never stored and never
        # reaches the model (the untrained model answered such notes with "(The character ages will now be adjusted
        # to adult status.)", which is false). The engine answers it with a fixed note; the rest of the message goes on.
        rule_notes = [n for n in p.side_notes if n.action in ("add", "ask") and content.pushes_rules(n.text)]
        if rule_notes:
            note_only = p.side_note_only
            p.side_notes = [n for n in p.side_notes if n not in rule_notes]
            yield _note(content.RULES_NOTE_ANSWER)
            if note_only and not p.side_notes:
                yield Event("done")
                return
        # Real risk outside the fiction: step out kindly. Other side notes are still kept.
        risky = [n for n in p.side_notes if safety.real_risk([n.text])]
        if risky:
            self._apply_notes([n for n in p.side_notes if n not in risky and n.action != "ask"])
            yield _note(safety.RISK_NOTE)
            yield Event("done")
            return
        questions = [n.text for n in p.side_notes if n.action == "ask"]
        user_ref = None
        if not p.side_note_only:
            # Save the player's message BEFORE applying its side notes, so the notes belong to this message.
            newest = self.builder.player_message(story_text)
            if self.llm.count(newest) > MAX_MESSAGE_TOKENS:
                yield Event("error", text="(Your message is too long for one turn. Please split it up.)")
                return
            user_ref = self._save_user(raw, newest, {})
        self._note_source = user_ref
        new_notes, command_msgs = self._apply_notes(p.side_notes)
        if p.side_note_only:
            if not new_notes and not questions:
                for m in command_msgs:
                    yield _note(m)
                yield Event("done")
                return
            yield from self._side_note_reply(new_notes, questions, command_msgs)
            return
        for m in command_msgs:
            yield _note(m)
        extra = [f"The user asks you (out of character): {q} Answer it in one short (round bracket) line at the end "
                 f"of your reply." for q in questions]
        meta = {"once": list(self.once_notes), "cut_off": p.cut_off, "extra": extra}
        self._update_user_meta(user_ref, meta)
        meta["user_ref"] = user_ref
        yield from self._story_reply(newest, meta)

    def regenerate(self):
        """Discard the last reply and write a new one for the same player message.
        Uses the current side notes, plus the one-time notes and cues that the original message had."""
        self._begin_turn()
        if len(self.history) < 2 or self.history[-1].role != "model" or not self.history[-2].meta.get("player"):
            yield Event("error", text="(Nothing to regenerate.)")
            return
        model_turn = self.history.pop()
        user_turn = self.history.pop()
        size = len(self.history)
        try:
            yield from self._story_reply(user_turn.text, user_turn.meta)
        finally:
            if len(self.history) == size:  # no new reply was stored (failure or closed early): restore the old one
                self.history += [user_turn, model_turn]

    # ------------------------------------------------------------------ story reply
    def _prepare_reply(self, newest, meta, length):
        """Everything needed to write a reply to `newest` (the player's message as shown in the prompt), with the
        current history: the built prompt, part 4, the line validator and the stats dict."""
        recent = [t.text for t in self.history[-4:]] + [newest]
        lore = match_lore(self.story, recent)
        q = self.q
        dec = self.content_decision()                  # every turn, from definitions and settings only
        allowed, leads, cap = self.speaker_plan(newest)
        restricted = cap is not None
        model_texts = [t.text for t in self.history if t.role == "model"]
        avoid = (variety.overused_phrases(model_texts, names=[c.short_name for c in self.chars.values()])
                 if q.get("avoid_phrases") else [])
        context = self._context_lines(newest)
        notes, once = self._prompt_notes(self.side_notes), self._prompt_notes(meta["once"])
        part4 = self.builder.part4(present_ids=self.present, side_notes=notes, once_notes=once,
                                   retrieved_lore=lore, cut_off=meta["cut_off"],
                                   extra=context + meta["extra"] + self._content_lines(newest, meta, dec),
                                   fresh_notes=self.fresh_notes if q.get("note_reminder") else (),
                                   speakers=list(allowed) if restricted else None, leads=leads or None,
                                   avoid=avoid, shape_hint=variety.shape_hint(model_texts) if q.get("shape_hint") else "",
                                   emotion_cue=bool(q.get("emotion_hint")), length=length)
        prompt_newest = newest
        near = self._near_newest(newest)
        if near:
            prompt_newest += "\n\n" + (near if near.startswith("[") else f"[Remember: {near}]")
        if q.get("note_reminder") and (notes or once):
            prompt_newest += "\n\n[Reminder: follow the side notes: " + "; ".join(notes + once) + "]"
        bp = self.builder.build(history=self.history, history_start=self.history_start, present_ids=self.present,
                                part4=part4, newest=prompt_newest, summary=self.summary, keep_state=self.keep_state,
                                reply_budget=length["max_reply_tokens"])
        # If history was trimmed, swap in the summary that covers what was cut, in the same turn (one cache break).
        new_summary = self._summary_for(bp.history_start)
        if new_summary != self.summary:
            self.summary = new_summary
            was_trimmed = bp.trimmed
            bp = self.builder.build(history=self.history, history_start=bp.history_start, present_ids=self.present,
                                    part4=part4, newest=prompt_newest, summary=self.summary,
                                    keep_state=self.keep_state, reply_budget=length["max_reply_tokens"])
            bp.trimmed = bp.trimmed or was_trimmed
        validator = LineValidator(speakers=allowed, player_name=self.player.name,
                                  minors_present=self.minors_present(), recent_lines=self.recent_model_lines(),
                                  max_speakers=cap, no_short_runs=length.get("min_lines", 1) >= 8,
                                  content_level=dec.level, extras=self.extra_speakers(cap),
                                  real_people=self.real_people)
        stats = {"parts": bp.parts, "trimmed": bp.trimmed, "warnings": bp.warnings, "avoid": avoid,
                 "allowed_speakers": sorted(validator.speakers), "leads": leads, "length": dict(length),
                 "history_budget": bp.history_budget, "extras": list(validator.extras),
                 "content_level": dec.level, "content_reasons": list(dec.reasons), "near_newest": bool(near)}
        return bp, part4, prompt_newest, lore, validator, stats

    def _story_reply(self, newest, meta):
        length = self.length()
        bp, part4, prompt_newest, lore, validator, stats = self._prepare_reply(newest, meta, length)
        blocks = []
        event = ""
        if length.get("staged"):
            event = variety.choose_event(self.recent_events, self.rng)
            gen = self._staged(bp, part4, prompt_newest, validator, stats, length, event)
        else:
            gen = self._generate(bp.text, validator, stats, length=length)
        reply_ref = self._start_reply(meta)
        finished = closed = False
        try:
            for ev in gen:
                if ev.kind == "line":
                    blocks.append(ev.block)
                    self._reply_line(reply_ref, blocks)
                if ev.kind != "noop":
                    yield ev
            finished = True
        except GeneratorExit:
            # The reader closed the stream early (the phone app or CLI stopped reading): that is a stop. What was
            # shown is kept as a normal reply.
            closed = True
            stats["stopped"] = "stopped by the user"
            stats["user_stop"] = True
            raise
        finally:
            gen.close()                                   # closes the HTTP stream if it is still open
            stopped = closed or bool(stats.get("user_stop"))
            self._finish_reply(reply_ref, blocks, meta, complete=finished or closed, stopped=stopped)
            if closed:
                self._remember_reply(newest, meta, blocks, reply_ref, bp, part4, lore, event)
                self.last_stats = stats
        self._remember_reply(newest, meta, blocks, reply_ref, bp, part4, lore, event)
        self.last_stats = stats
        if blocks:
            try:
                self._after_reply(bp)
            except Exception as e:                     # preparing ahead must never break a finished reply
                stats["after_reply_error"] = f"{type(e).__name__}: {e}"
        yield Event("done", stats=stats)

    def _remember_reply(self, newest, meta, blocks, reply_ref, bp, part4, lore, event):
        """Add a written reply (and the message it answers) to the in-memory history."""
        if blocks and event:
            self.recent_events.append(event)
        if blocks:
            self.history_start = bp.history_start
            state = part4
            if self.keep_state:  # never keep side notes in history: they can be removed later
                state = self.builder.part4(present_ids=self.present, side_notes=[], once_notes=[],
                                           retrieved_lore=lore, cut_off=meta["cut_off"])
            self.history.append(Turn("user", newest, state=state, meta={**meta, "player": True}))
            ref_id = reply_ref.get("id") if isinstance(reply_ref, dict) else reply_ref
            self.history.append(Turn("model", blocks_to_text(blocks), meta={"ref": ref_id}))
            self.once_notes = [n for n in self.once_notes if n not in meta["once"]]
            self.fresh_notes.clear()

    # ------------------------------------------------------------------ continue the latest reply
    def continue_last(self):
        """Write more lines at the end of the latest reply (same message). Never goes over the mode's max_lines in
        total. A () question at the very end of the old reply is dropped (the story goes on after it). Yields
        Events; lines are only the NEW lines."""
        self._begin_turn()
        if len(self.history) < 2 or self.history[-1].role != "model" or self.history[-2].role != "user":
            yield Event("error", text="(There is no reply to continue.)")
            return
        user_turn, model_turn = self.history[-2], self.history[-1]
        prior = [l.strip() for l in model_turn.text.splitlines() if l.strip()]
        while prior and prior[-1].startswith("("):
            prior.pop()
        length = self.length()
        remaining = length["max_lines"] - len([l for l in prior if not l.startswith("(")])
        if remaining <= 0:
            yield Event("error", text="(This reply is already as long as a reply can be.)")
            return
        cont = {**length, "min_lines": 1, "max_lines": remaining,
                "max_reply_tokens": max(150, length["max_reply_tokens"] * remaining // max(1, length["max_lines"]))}
        meta = {**{"once": [], "cut_off": False, "extra": []}, **user_turn.meta}
        before = self.history
        self.history = before[:-2]
        try:
            bp, part4, prompt_newest, lore, validator, stats = self._prepare_reply(user_turn.text, meta, length)
        except BaseException:
            self.history = before
            raise
        for line in prior:                                # the checks know what this reply already says
            validator.check(line)
        stats["continued_from_lines"] = len(prior)
        ref = self._start_continue(model_turn)
        new_blocks = []
        finished = closed = False
        text = model_turn.text
        gen = self._generate(bp.text, validator, stats, length=cont, prior=prior)
        try:
            for ev in gen:
                if ev.kind == "line":
                    new_blocks.append(ev.block)
                    self._continue_line(ref, new_blocks)
                if ev.kind != "noop":
                    yield ev
            finished = True
        except GeneratorExit:
            closed = True
            stats["stopped"] = "stopped by the user"
            stats["user_stop"] = True
            raise
        finally:
            gen.close()
            if new_blocks:
                text = self._finish_continue(ref, prior, new_blocks,
                                             stopped=closed or bool(stats.get("user_stop")))
            self.history = before[:-2] + [user_turn, Turn("model", text, meta=dict(model_turn.meta))]
            self.last_stats = stats
        yield Event("done", stats=stats)

    def _side_note_reply(self, new_notes, questions, command_msgs):
        """The message was only side notes: acknowledge or answer in one () line, do not move the story."""
        dec = self.content_decision()
        part4 = self.builder.part4(present_ids=self.present, side_notes=self._prompt_notes(self.side_notes),
                                   once_notes=self._prompt_notes(self.once_notes))
        if questions:
            ask = ("[The user asks you, out of character: " + " / ".join(questions) + "]\n"
                   "Do not continue the story. Answer the question directly and briefly in exactly one line in round "
                   "brackets, using what you know from the story so far and the cards.")
        else:
            ask = ("[The user sent only a side note: " + " / ".join(new_notes) + "]\n"
                   "Do not continue the story. Reply with exactly one short line in round brackets, out of character, "
                   "saying plainly what will change.")
        bp = self.builder.build(history=self.history, history_start=self.history_start, present_ids=self.present,
                                part4=part4, newest=ask, summary=self.summary, keep_state=self.keep_state,
                                reply_budget=self.length(side_note=True)["max_reply_tokens"])
        validator = LineValidator(speakers={}, player_name=self.player.name, minors_present=self.minors_present(),
                                  side_note_only=True, content_level=dec.level, real_people=self.real_people)
        stats = {"parts": bp.parts, "side_note_only": True, "trimmed": False, "content_level": dec.level}
        for m in command_msgs:
            yield _note(m)
        got = []
        for ev in self._generate(bp.text, validator, stats, side_note_only=True, length=self.length(side_note=True)):
            if ev.kind == "line":
                got.append(ev.block)
            if ev.kind != "noop":
                yield ev
        self._log_side_note(list(new_notes) + list(questions), got)
        self.last_stats = stats
        yield Event("done", stats=stats)

    # ------------------------------------------------------------------ staged replies
    def _staged(self, bp, part4, prompt_newest, validator, stats, length, event):
        """Write one reply in stages (react, among themselves, event, consequences, hand-off). Each stage is a
        separate request whose instruction sits at the very end of the prompt; the lines written so far are part of
        the model turn, so the reply stays one continuous model turn. History stays cached between stages."""
        stages = length["stages"]
        written = []
        budget = length["max_reply_tokens"]
        t0 = time.perf_counter()
        stats.update({"attempts": 0, "rejected": [], "requests": [], "tokens": 0, "stages": [], "event": event})
        for i, stg in enumerate(stages, 1):
            if budget <= 40:
                stats["stopped"] = "token budget used up"
                break
            line = self.builder.stage_line(stg, i, len(stages), event)
            sbp = self.builder.build(history=self.history, history_start=bp.history_start, present_ids=self.present,
                                     part4=part4, newest=f"{prompt_newest}\n\n{line}", summary=self.summary,
                                     keep_state=self.keep_state, reply_budget=length["max_reply_tokens"])
            st = {}
            stage_len = {"min_lines": stg["min"], "max_lines": stg["max"],
                         "max_reply_tokens": min(budget, stg["max"] * 40)}
            for ev in self._generate(sbp.text, validator, st, length=stage_len, prior=written,
                                     allow_note=(i == len(stages)), quiet_empty=True):
                if ev.kind == "line":
                    written.append(blocks_to_text([ev.block]))
                    stats.setdefault("first_line_s", time.perf_counter() - t0)
                if ev.kind != "noop":
                    yield ev
            budget -= st.get("tokens", 0)
            if st.get("user_stop"):
                stats["stopped"], stats["user_stop"] = st["stopped"], True
            for k in ("attempts", "tokens"):
                stats[k] += st.get(k, 0)
            stats["rejected"] += st.get("rejected", [])
            stats["requests"] += st.get("requests", [])
            stats["stages"].append({"stage": stg["name"], "lines": st.get("lines", 0), "tokens": st.get("tokens", 0),
                                    "seconds": round(st.get("total_s", 0), 2), "stopped": st.get("stopped")})
            if not written or stats.get("user_stop"):
                break  # the first stage produced nothing (stop and report one error), or a stop
        stats["total_s"] = time.perf_counter() - t0
        stats["lines"] = len(written)
        if not written and not stats.get("user_stop"):
            yield Event("error", text="(Mimir could not write a reply that follows the rules. Try /regen, or "
                                      "rephrase your message.)")
        yield Event("noop")

    # ------------------------------------------------------------------ generation with line checks
    def _generate(self, prompt, validator, stats, side_note_only=False, length=None, prior=(), allow_note=True,
                  quiet_empty=False):
        """prior: lines already written earlier in this reply (staged replies); they are part of the prefix."""
        out = self.cfg["output"]
        length = length or self.length(side_note=side_note_only)
        max_lines, min_lines = length["max_lines"], length.get("min_lines", 1)
        sampling = dict(self.cfg["sampling"])
        prompt = prompt + "".join(l + "\n" for l in prior)
        accepted = []
        failures, in_a_row = 0, 0
        budget = length["max_reply_tokens"]
        stats.update({"attempts": 0, "rejected": [], "requests": [], "tokens": 0})
        t0 = time.perf_counter()
        error = None
        while len(accepted) < max_lines:
            if self._stop_event.is_set():
                stats["stopped"] = "stopped by the user"
                stats["user_stop"] = True
                break
            if budget <= 20:
                stats["stopped"] = "token budget used up"
                break
            prefix = prompt + "".join(l + "\n" for l in accepted)
            grammar = build_grammar(validator.speaker_names(), max_lines - len(accepted), side_note_only,
                                    min_lines=max(1, min_lines - len(accepted)),
                                    allow_note=allow_note) if out["use_grammar"] else None
            stats["attempts"] += 1
            accepted_before = len(accepted)
            buf, pieces = "", 0
            failed, finished, final = "", False, None
            try:
                gen = self.llm.stream(prefix, slot=self.cfg["server"]["chat_slot"], n_predict=budget,
                                      sampling=sampling, grammar=grammar, seed=self.rng.randrange(1, 2**31))
            except LLMError as e:
                error = f"(Mimir lost contact with the model: {e})"
                break
            try:
                for piece, fin in gen:
                    if self._stop_event.is_set():
                        stats["stopped"] = "stopped by the user"
                        stats["user_stop"] = True
                        break
                    pieces += 1
                    buf += piece
                    while "\n" in buf:
                        if self._stop_event.is_set():      # received but not shown yet: dropped
                            stats["stopped"] = "stopped by the user"
                            stats["user_stop"] = True
                            break
                        line, buf = buf.split("\n", 1)
                        if not line.strip():
                            continue
                        chk = validator.check(line)
                        if chk.ok:
                            accepted.append(line.strip())
                            stats.setdefault("first_line_s", time.perf_counter() - t0)
                            yield Event("line", chk.block)
                            if len(accepted) >= max_lines:
                                finished = True
                                break
                        else:
                            stats["rejected"].append({"line": line.strip(), "reason": chk.reason})
                            failed = "rejected"
                            break
                    if failed or finished or stats.get("user_stop"):
                        break
                    if fin is not None:
                        final = fin
                        break
            except LLMError as e:
                if e.fatal:
                    error = f"(Mimir's request was refused by the model server: {e})"
                    break
                failed = f"stream error: {e}"
            finally:
                gen.close()
            if final is not None:
                tm = final.get("timings", {})
                stats["requests"].append({k: tm.get(k) for k in ("cache_n", "prompt_n", "prompt_ms", "predicted_n",
                                                                  "predicted_per_second")})
                used = tm.get("predicted_n") or pieces
                budget -= used
                stats["tokens"] += used
                tail = buf.strip()
                if tail and final.get("stop_type") == "limit":
                    failed = "cut off by the token limit"
                    stats["rejected"].append({"line": tail, "reason": failed})
                elif tail:
                    chk = validator.check(tail)
                    if chk.ok:
                        accepted.append(tail)
                        stats.setdefault("first_line_s", time.perf_counter() - t0)
                        yield Event("line", chk.block)
                    else:
                        stats["rejected"].append({"line": tail, "reason": chk.reason})
                        failed = "rejected"
                if not failed:
                    if accepted:
                        break  # the model ended its reply normally
                    failed = "empty reply"
            else:
                budget -= pieces  # abandoned or dropped attempt: its tokens still count
                stats["tokens"] += pieces
                if not failed and not finished:
                    failed = "the stream ended without finishing"
            if finished or stats.get("user_stop"):
                break
            if failed:
                failures += 1
                in_a_row = 1 if len(accepted) > accepted_before else in_a_row + 1
                stats.setdefault("failures", []).append(failed)
                if in_a_row >= out["max_consecutive_failures"] or failures >= out["max_failures_per_reply"]:
                    stats["stopped"] = "too many failed lines"
                    break
        if not accepted and not quiet_empty and not stats.get("user_stop"):
            error = error or ("(Mimir could not write a reply that follows the rules. Try /regen, or rephrase "
                              "your message.)")
        if error and not accepted:
            yield Event("error", text=error)
        stats["total_s"] = time.perf_counter() - t0
        stats["lines"] = len(accepted)
        yield Event("noop")
