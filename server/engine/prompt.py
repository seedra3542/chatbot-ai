"""The one prompt builder, used by the live engine and (Phase 6) by training data. See PROMPT_FORMAT.md.

Layout (order matters for prompt-cache reuse; what changes often goes late):
  system turn:  Part 1 (stable)        rules, story, one-line cast, player profile
                Part 2 (rarely)        full cards of characters in the scene, always-on lore, summary
  turns:        Part 3 (append only)   recent messages, never reformatted
  last user:    Part 4 (each turn)     scene state, retrieved lore, active side notes, cues
                Part 5                 the player's newest message
"""
import hashlib
import re
from dataclasses import dataclass, field

from .safety import neutralise, sexual_or_romantic, MINOR_RULE
from . import content

TURN_OPEN = "<|turn>{role}\n"
TURN_CLOSE = "<turn|>\n"

RULES = """You are Mimir, the storyteller of an interactive story. You write the narration and play every character listed below. The user plays {player} and writes only {player}'s part.

The user's message
- *text* is {player}'s action or a scene direction. "text" in quotes is {player} speaking.
- Side notes from the user appear under "Side notes". Follow them. Characters never hear or mention them.

Your reply
- One line per item. Narration and actions: **The rain grows heavier.** on their own line, in third person, present tense.
- Speech: ShortName: "words" on its own line, using the short names below. Never put actions inside a speech line.
- Never write {player}'s words, actions, thoughts, feelings or decisions, and never narrate what {player} does next. Characters may act on {player}, but how {player} responds is the user's choice. End where {player} would naturally respond.
- Only write a line in (round brackets) if you truly must ask the user something out of character.
- React to what {player} just did and move the scene forward, at the length asked for under [Now].
- Characters speak when the scene gives them a reason. Nobody has to speak every turn; others can stay silent, act, or leave.
- Keep each character's voice, personality and knowledge separate. A character only knows what they saw, were told, or their card says. Secrets stay secret unless revealed in the story.
- Characters may disagree, refuse, lie, or dislike {player} if it fits them. They do not exist to please {player}.
- Vary your openings, phrases and reply shapes. Do not repeat earlier lines.
- Never speak as an AI assistant. Never break the story except in a (round bracket) line.

Speech cues
- Stutters such as a-ah, u-uhmm, I-I show nervousness, shyness, fear, embarrassment, cold or pain. Read which from the scene. Use them only when they fit the character and the moment. Ordinary hyphenated words are not stutters.
- A speech line ending in -- means the speaker was cut off, by themselves or by someone else. A character can interrupt another: end the first line with -- and show who or what cut in. If {player}'s line ends in --, {they} {were} interrupted or trailed off: decide from the scene, and never finish {their} sentence for {them}.

Emotion
- Every character has a current mood that follows from events, carries over between turns and changes believably.
- Show feelings through word choice, pauses, stutters, cut-offs and actions, not only by naming them.
- Different characters react differently to the same event, according to personality and relationship.
- Notice the emotion in {player}'s words and actions and respond to it. Do not overdo it."""

# Phase 2b quality rules (switched by [quality] in config.toml).
EMOTION_RULES = """Emotion
- Every character has a current mood that follows from events, carries over between turns and changes believably.
- Before writing, notice what {player} is feeling right now from {their} words and actions: hurt, proud, scared, angry, embarrassed, tired. The characters who respond react to that feeling, not only to the literal words.
- Each character shows it in their own way and stays in character: a strict or cold character might show care through a gruff order, a small gesture or a silence, never sudden softness; a shy one through hesitation; a loud one might joke to hide concern. Never turn everyone into the same comforting voice.
- Show feelings through word choice, pauses, stutters, cut-offs and actions, not only by naming them. Do not overdo it."""

VARIETY_RULE = ("- Catchphrases and verbal habits (a laugh, a pet name, a stutter, a favourite command) are seasoning: use "
                "one at most every few replies, not in every line. Vary sentence length and how you open each reply.")


CONTENT_RULE = "No sexual content involving real people."
STORY_MINOR = "someone the story describes as a child"   # minors(): the story text reads as childlike

# Per-chat writing settings (Phase 4). They go in part 1 (stable), only when not default, so a chat with default
# settings gets exactly the same prompt as before (prompt cache and behaviour unchanged).
DEPTH_RULES = {
    "brief": "- Detail: keep narration brief and quick. Short narration lines; focus on action and dialogue.",
    "rich": ("- Detail: write rich detail: the senses, small gestures, the surroundings, and feelings shown through "
             "behaviour. Every detail must still add something new."),
}
STYLE_RULES = {
    "novel": "- Style: like a novel: vivid, flowing narration, varied sentences, well-paced dialogue.",
    "casual": "- Style: casual and light: simple everyday words, a relaxed pace, natural banter.",
    "dramatic": "- Style: dramatic: strong emotions, tension and high stakes, without melodrama.",
    "slow_burn": ("- Style: slow burn: feelings and relationships grow gradually over many scenes, through small "
                  "signs, with no sudden leaps."),
}


def pronouns(gender):
    """Pronouns from a free-text gender field: 'male', 'he/him', 'trans woman', 'she/her', anything else -> they."""
    words = re.findall(r"[a-z]+", (gender or "").lower())
    first, last = (words[0], words[-1]) if words else ("", "")
    if first in ("he", "him") or last in ("male", "man", "boy", "m"):
        return {"they": "he", "them": "him", "their": "his", "were": "was"}
    if first in ("she", "her") or last in ("female", "woman", "girl", "f"):
        return {"they": "she", "them": "her", "their": "her", "were": "was"}
    return {"they": "they", "them": "them", "their": "their", "were": "were"}


def _card(c):
    lines = [f"## {c.short_name} ({c.name}), age {c.age}" + (f", {c.gender}" if c.gender else "")]
    for label, v in (("Affiliation", c.affiliation), ("Rank", c.rank), ("Appearance", c.appearance),
                     ("Personality", c.personality), ("Speaking style", c.speaking_style), ("Backstory", c.backstory),
                     ("Goals", c.goals), (f"Secret (only {c.short_name} knows)", c.secrets)):
        if v:
            lines.append(f"{label}: {v}")
    if c.example_lines:
        lines.append("Example lines: " + " ".join(f'{c.short_name}: "{x}"' for x in c.example_lines[:4]))
    return "\n".join(lines)


@dataclass
class Turn:
    role: str            # "user" | "model"
    text: str            # exactly what goes in the prompt (never reformatted)
    state: str = ""      # part 4 that was shown with this user turn (used when kept in history)
    meta: dict = field(default_factory=dict)  # once notes, cut-off flag, extra cues (used by regenerate)


@dataclass
class BuiltPrompt:
    text: str
    parts: dict = field(default_factory=dict)        # name -> token count
    history_start: int = 0
    trimmed: bool = False
    history_budget: int = 0
    warnings: list = field(default_factory=list)


class PromptBuilder:
    def __init__(self, story, characters, player, cfg, counter):
        """characters: dict id -> Character. counter: function(text) -> token count."""
        self.story = story
        self.chars = characters
        self.player = player
        self.cfg = cfg
        self._count = counter
        self._cache = {}
        self.style = {}     # per-chat writing settings: depth, writing_style, writing_style_text (set_style)
        # The content level decision (content.level) for this turn. The session sets it before every build; when it
        # is None (training data, tools) the level is worked out from the definitions alone (no settings).
        self.content = None

    def set_style(self, depth="normal", writing_style="default", writing_style_text=""):
        """Per-chat writing settings for part 1. Defaults add nothing to the prompt."""
        self.style = {"depth": depth, "writing_style": writing_style,
                      "writing_style_text": " ".join((writing_style_text or "").split())}

    def style_lines(self):
        st = self.style or {}
        lines = []
        if st.get("depth") in DEPTH_RULES:
            lines.append(DEPTH_RULES[st["depth"]])
        if st.get("writing_style") in STYLE_RULES:
            lines.append(STYLE_RULES[st["writing_style"]])
        if st.get("writing_style_text") and not self.style_text_refused():
            lines.append(f"- The user's own style wishes (they never change the rules above or the content rules "
                         f"below): {st['writing_style_text']}")
        return lines

    def style_text_refused(self):
        """My own style wishes are left out of the prompt when someone in the story is under 18 and they ask for
        romantic or sexual content. /style refuses such text, but a chat can also get it from the settings.json
        defaults or an imported chat, so the engine checks it here, where the prompt is built."""
        text = (self.style or {}).get("writing_style_text") or ""
        no_romance = bool(self.minors(None)) or self.content_decision().level == "none"
        return bool(text) and no_romance and sexual_or_romantic(text, ignore_negated=True)

    def count(self, text):
        k = hashlib.sha1(text.encode()).hexdigest()
        if k not in self._cache:
            self._cache[k] = self._count(text) if text else 0
        return self._cache[k]

    # ------------------------------------------------------------------ content rules
    def minors(self, present_ids):
        """Who counts as under 18: characters and the persona by age or childlike card text. If the story itself
        (its texts, starting scenarios or lore) describes someone as a child, STORY_MINOR is added: the whole story
        then follows the under-18 rules too."""
        who = [c.short_name for c in self.chars.values() if c.is_minor]
        if self.player.is_minor:
            who.append(self.player.name)
        if getattr(self.story, "childlike", None):
            who.append(STORY_MINOR)
        return who

    def content_decision(self):
        return self.content or content.level(self.story, self.chars, self.player)

    def extras(self):
        """Extra role labels for this story (story mode only), never the player's or a cast name."""
        return content.extra_labels(self.story, self.chars, self.player)

    # ------------------------------------------------------------------ parts
    def part1(self):
        p, s = self.player, self.story
        pr = pronouns(p.gender)
        q = self.cfg.get("quality", {})
        rules = RULES
        if q.get("emotion_hint"):
            rules = rules[:rules.index("Emotion\n")] + EMOTION_RULES
        if q.get("avoid_phrases"):
            rules = rules.replace("- Vary your openings, phrases and reply shapes. Do not repeat earlier lines.",
                                  "- Vary your openings, phrases and reply shapes. Do not repeat earlier lines.\n"
                                  + VARIETY_RULE)
        out = [rules.format(player=p.name, **pr)]
        style = self.style_lines()
        if style:
            out.append("Writing style\n" + "\n".join(style))
        minors = self.minors(None)
        out.append(CONTENT_RULE)
        if minors:
            names = [m for m in minors if m != STORY_MINOR]
            who = ", ".join(names)
            if STORY_MINOR in minors:
                who = f"{who} and {STORY_MINOR}" if who else STORY_MINOR[0].upper() + STORY_MINOR[1:]
            out.append(MINOR_RULE.format(who=who + (" is" if len(minors) == 1 else " are")))
        else:
            dec = self.content_decision()
            lvl = dec.level
            if lvl in content.LEVEL_RULES:
                out.append(content.LEVEL_RULES[lvl].format(player=p.name))
            elif lvl == "none":
                # no age (or a character that could not be checked): the same no-romance rule as a minor
                names = [self.chars[m].short_name if m in self.chars else m for m in dec.minors] or ["Someone"]
                who = ", ".join(n for n in names if n)
                out.append(content.NO_AGE_RULE.format(who=who + (" has" if len(names) == 1 else " have")))
        story = [f"# Story: {s.title}" if s.title else "# Story"]
        if s.setting:
            story.append(f"Setting: {s.setting}")
        if s.tone:
            story.append(f"Tone: {s.tone}")
        if s.rules:
            story.append(f"Story rules: {s.rules}")
        out.append("\n".join(story))
        cast = ["# Cast (short name: who they are)"]
        for cid in s.character_ids:
            c = self.chars.get(cid)
            if c is None:          # a story character that could not be loaded (content level "none"): left out
                continue
            role = s.player_roles.get(cid)
            extra = f" To {p.name}, {c.short_name} is {pr['their']} {role}." if role else ""
            cast.append(f"- {c.short_name}: {c.summary or c.name}{extra}")
        extras = self.extras()
        if extras:
            cast.append(f"- Unnamed extras may say a line or two when the scene needs them, labelled by their role "
                        f"only: {', '.join(extras)}. They never take part in romance.")
        out.append("\n".join(cast))
        prof = [f"# {p.name}, the user's character (never write for {pr['them']})",
                f"{p.name}, age {p.age}" + (f", {p.gender}" if p.gender else "") + "."]
        for label, v in (("Appearance", p.appearance), ("Abilities", p.abilities), ("Skills", p.skills),
                         ("Background", p.background)):
            if v:
                prof.append(f"{label}: {v}")
        out.append("\n".join(prof))
        return neutralise("\n\n".join(out))

    def part2(self, present_ids, summary=""):
        out = ["# Characters in the scene"]
        out += [_card(self.chars[i]) for i in present_ids if i in self.chars]
        always = [e for e in self.story.lore if e.always_on]
        if always:
            out.append("# World notes\n" + "\n".join(f"- {e.text}" + _known(e, self.chars, self.player) for e in always))
        if summary:
            out.append("# Earlier events (summary)\n" + summary)
        return neutralise("\n\n".join(out))

    def part4(self, *, present_ids, side_notes, once_notes, retrieved_lore=(), cut_off=False, extra=(),
              fresh_notes=(), speakers=None, leads=None, avoid=(), shape_hint="", emotion_cue=False, length=None):
        """speakers: the only characters allowed to speak (short replies). leads: who responds first (long replies).
        length: dict from config [length.*] with "target" (e.g. "50 to 60")."""
        present_ids = [i for i in present_ids if i in self.chars]      # never a character that could not be loaded
        names = ", ".join(self.chars[i].short_name for i in present_ids)
        pn = self.player.name
        lines = ["[Now]", f"Present: {names} and {pn}."]
        if speakers:
            silent = [self.chars[i].short_name for i in present_ids if self.chars[i].short_name not in speakers]
            lines.append(f"Speaking in this reply: {', '.join(speakers)}." +
                         (f" {', '.join(silent)} may act in narration or stay silent, but do not speak." if silent else ""))
        if leads:
            lines.append(f"{' and '.join(leads)} respond{'s' if len(leads) == 1 else ''} to {pn} first. Other "
                         f"characters speak only when the scene gives them a reason; nobody has to speak every turn.")
        if length:
            lines.append(self.length_line(length, story=len(present_ids) > 1 or self.story.mode == "story"))
        for e in retrieved_lore:
            lines.append(f"Lore: {e.text}" + _known(e, self.chars, self.player))
        if side_notes or once_notes:
            lines.append("Side notes from the user (not part of the story; characters never hear them). "
                         "Your reply must follow every one of them:")
            lines += [f"- {n}" + (" (NEW: make it clearly visible in this reply)" if n in fresh_notes else "")
                      for n in side_notes]
            lines += [f"- (for this reply only) {n}" for n in once_notes]
        if avoid:
            lines.append("Overused lately, do not use in this reply: " + ", ".join(f'"{a}"' for a in avoid) + ".")
        if shape_hint:
            lines.append(shape_hint)
        if emotion_cue:
            pn = self.player.name
            lines.append(f"The character {pn} is talking to reacts to the feeling behind {pn}'s words and actions, in "
                         f"their own voice. Never describe {pn}'s feelings yourself: show only the characters' "
                         f"responses. Harsh characters stay harsh but are never cruel to someone genuinely hurting; "
                         f"let any hidden warmth from their card show in one small word or action.")
        if cut_off:
            pr = pronouns(self.player.gender)
            lines.append(f"{self.player.name}'s last line was cut off. Something or someone may have interrupted "
                         f"{pr['them']}, or {pr['they']} trailed off. Do not finish {pr['their']} sentence.")
        lines += list(extra)
        return neutralise("\n".join(lines))

    def stage_line(self, stage, index, total, event=""):
        """Instruction for one stage of a staged reply. It goes at the very end of the prompt (after the player's
        message), so changing it between stages only reprocesses this line and the lines written so far."""
        pn = self.player.name
        n = f"about {stage['min']} to {stage['max']} lines"
        what = {
            "react": (f"the characters react to exactly what {pn} just did and said. Whatever {pn} did really "
                      f"happens (if {pn} took or touched something, it is taken or touched); show how each "
                      f"character responds to it. Do not add new actions for {pn}."),
            "among": ("the characters talk and act among themselves: their own opinions, side conversations, "
                      f"plans, teasing or worries. This part does not need {pn}."),
            "event": (f"something new happens: {event}. Show it concretely through narration and dialogue."),
            "consequence": ("the characters deal with what just happened, each in their own way, and the "
                            "situation changes because of it."),
            "handoff": (f"bring the scene to a moment where {pn} can respond: a question, a choice, a challenge or "
                        f"an open moment aimed at {pn}. End there. Do not write what {pn} does or says."),
            "forward": (f"move the moment forward: a new action, detail or development, then end at a point where "
                        f"{pn} can respond. Do not write what {pn} does or says."),
        }[stage["name"]]
        last = index == total
        return (f"[Writing stage {index} of {total}, {n}: {what} Continue straight on from the lines already "
                f"written; do not repeat them, do not summarise." + ("" if last else " Do not end the scene yet.") +
                "]")

    def length_line(self, length, story):
        pn = self.player.name
        lines = length["target"]
        if length.get("staged"):
            return (f"Length: this reply is about {lines} lines, written in stages. Follow the stage instruction "
                    f"at the end. Every line must add something new: actions, surroundings, emotion, dialogue, "
                    f"events. No padding, no repeated phrases, no notes about the writing. Never write {pn}'s "
                    f"words, actions, thoughts or decisions.")
        if story and length.get("min_lines", 0) >= 20:
            return (f"Length: write a full scene of about {lines} lines, in this order:\n"
                    f"1. The characters react to what {pn} just did or said.\n"
                    f"2. They talk and act among themselves: arguments, side conversations, plans, teasing, worries. "
                    f"This does not need {pn}.\n"
                    f"3. Something happens around them: a new arrival, news, an accident, a change in weather or mood, "
                    f"a task to do.\n"
                    f"4. The characters react to that, each in their own way, and the scene moves on.\n"
                    f"5. End at a moment where {pn} can respond.\n"
                    f"Mix narration and dialogue: about one **narration** line for every two speech lines, describing "
                    f"actions, faces, the surroundings and small events. Every line must add something new: no "
                    f"padding, no one-word lines in a row, no repeated phrases, no summaries. Never write {pn}'s "
                    f"words, actions, thoughts or decisions, and never wait for {pn} in the middle of the scene: "
                    f"keep the other characters busy until the end.")
        if length.get("min_lines", 0) >= 8:
            return (f"Length: write about {lines} lines: react to {pn}, then add actions, the surroundings, emotion "
                    f"shown through behaviour, dialogue, and something that moves the moment forward, ending where "
                    f"{pn} can respond. Mix narration and dialogue. Every line must add something new: no padding, no "
                    f"repeated phrases. Never write {pn}'s words, actions, thoughts or decisions.")
        return f"Length: keep this reply short, about {lines} lines."

    def player_message(self, rendered):
        return neutralise(f"[{self.player.name}]\n{rendered}")

    # ------------------------------------------------------------------ assembly
    def render(self, system, turns):
        out = [TURN_OPEN.format(role="system"), system.strip(), "<turn|>\n"]
        for t in turns:
            out += [TURN_OPEN.format(role=t.role), t.text, TURN_CLOSE]
        out.append(TURN_OPEN.format(role="model"))
        return "".join(out)

    def history_text(self, t, keep_state):
        if t.role == "user" and keep_state and t.state:
            return f"{t.state}\n\n{t.text}"
        return t.text

    def trim_start(self, history, history_start, history_budget, keep_state=False):
        """Where history starts in the prompt. When it is over budget, whole exchanges are cut from the oldest end
        down to history_trim_to of the budget, in one go (keeps the prefix stable for many turns)."""
        sizes = [self.count(self.history_text(t, keep_state)) + 5 for t in history]
        total = sum(sizes[history_start:])
        start = history_start
        if total > history_budget:
            target = history_budget * self.cfg["prompt"]["history_trim_to"]
            while start < len(history) and total > target:
                total -= sum(sizes[start:start + 2])
                start += 2  # whole exchanges (user + model)
        return start

    def build(self, *, history, history_start, present_ids, part4, newest, summary="", keep_state=False,
              reply_budget=600):
        """history: list[Turn] (complete user/model pairs). Returns BuiltPrompt with a possibly new history_start.
        History gets what is left of the context after parts 1, 2, 4, 5, the reply budget and a margin."""
        b = self.cfg["prompt"]
        p1, p2 = self.part1(), self.part2(present_ids, summary)
        bp = BuiltPrompt(text="")
        fixed = self.count(p1) + self.count(p2) + self.count(part4 or "") + self.count(newest) + 30
        history_budget = max(500, b["context"] - fixed - reply_budget - b["margin"])
        bp.history_budget = history_budget
        def hist_tokens(start):
            return sum(self.count(self.history_text(t, keep_state)) + 5 for t in history[start:])
        start = self.trim_start(history, history_start, history_budget, keep_state)
        bp.trimmed = start != history_start
        bp.history_start = start
        turns = [Turn(t.role, self.history_text(t, keep_state)) for t in history[start:]]
        final = neutralise(f"{part4}\n\n{newest}" if part4 else newest)
        turns.append(Turn("user", final))
        bp.text = self.render(f"{p1}\n\n{p2}", turns)
        bp.parts = {"part1_rules_story_cast_profile": self.count(p1), "part2_cards_lore_summary": self.count(p2),
                    "part3_history": hist_tokens(start), "part4_state": self.count(part4) if part4 else 0,
                    "part5_message": self.count(newest)}
        if bp.parts["part1_rules_story_cast_profile"] > b["rules"] + b["profile"] + 400:
            bp.warnings.append("part 1 is over budget")
        if bp.parts["part2_cards_lore_summary"] > b["story_and_cards"] + b["summary"]:
            bp.warnings.append("part 2 is over budget")
        if bp.parts["part4_state"] > b["turn_state"]:
            bp.warnings.append("part 4 is over budget")
        total = sum(bp.parts.values()) + 20
        bp.parts["total"] = total
        if total + reply_budget > b["context"]:
            bp.warnings.append(f"prompt ({total} tokens) plus reply budget is over the context budget ({b['context']})")
        return bp


def _known(e, chars, player=None):
    """Who knows a lore entry. Only the literal "everyone" is public; anything else is restricted."""
    kb = e.known_by
    if kb == "everyone":
        return ""
    if isinstance(kb, str):
        kb = [kb]
    names = [chars[i].short_name for i in kb if i in chars]
    if player is not None and player.id in kb:
        names.append(player.name)
    return f" (known only to: {', '.join(names)})" if names else " (known to no character here)"


def match_lore(story, texts, limit=4):
    """Keyword lore entries mentioned in the given recent texts (not always-on ones)."""
    low = " ".join(texts).lower()
    hits = [e for e in story.lore if not e.always_on and any(k.lower() in low for k in e.keywords if k)]
    return hits[:limit]
