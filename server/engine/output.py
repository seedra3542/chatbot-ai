"""Output control: grammar, per-line validation and conversion to blocks.

A reply is a sequence of lines, each one of:
  **narration or action**
  ShortName: "speech"
  (a short out-of-character line to the player, only when really needed)
"""
import re
from dataclasses import dataclass, asdict

from . import safety
from .content import MAX_ROMANCE
from .expressions import choose_expression

DIRECTION_RE = re.compile(r"^\*\*([^*\n]+?)\*\*$")
SPEECH_RE = re.compile(r'^([A-Za-z][A-Za-z\' -]{0,30}): "([^"\n]+)"$')
NOTE_RE = re.compile(r"^\(([^()\n]+)\)$")
# The model talking about the writing instead of writing: "I need to know Hyun's reaction", "the user", "this scene".
META_RE = re.compile(r"\b(?:the user|user's|as an ai|this (?:scene|reply|response)|the (?:scene|reply) (?:is|needs|requires)|"
                     r"i (?:need|will|must|should) (?:to )?(?:know|continue|wait|write|make sure|ensure)|"
                     r"(?:hit|meet|follow) (?:all )?the requirements|word count|line count|self-correction|"
                     r"the scene is (?:set|ready|locked|suspended)|ready for (?:the user|\w+'s next)|"
                     r"(?:writing )?stage \d+(?: of \d+)?\b|stage (?:complete|done))", re.I)


# ---------------------------------------------------------------------- grammar
def _gbnf_str(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_grammar(speaker_names, max_lines=8, side_note_only=False, min_lines=1, allow_note=True):
    """GBNF for llama.cpp. Speakers are limited to the given names (the player's name is never included).
    The model cannot end the reply before min_lines lines, nor write more than max_lines."""
    if side_note_only:
        return 'root ::= "(" [^()\\n ] [^()\\n]{1,300} ")"\n'
    names = " | ".join(_gbnf_str(n) for n in sorted(set(speaker_names), key=len, reverse=True))
    rest = max(0, max_lines - 1)
    least = min(rest, max(0, min_lines - 1))
    if not names:  # nobody may speak: narration only
        return (f'root ::= line ("\\n" "\\n"? line){{{least},{rest}}}\n'
                'line ::= dir\n'
                'dir ::= "**" [^*\\n ] [^*\\n]{1,600} "**"\n')
    # Every line must start with a non-space character, so empty lines are impossible.
    # A (note) to the user may only be the very last line, after the minimum: mid-scene the model must keep the
    # story going instead of handing the turn back ("(What does Hyun do?)").
    return (
        (f'root ::= line ("\\n" "\\n"? line){{{least},{max(least, rest - 1)}}} ("\\n" "\\n"? note)?\n'
         if allow_note else f'root ::= line ("\\n" "\\n"? line){{{least},{rest}}}\n') +
        'line ::= dir | speech\n'
        'dir ::= "**" [^*\\n ] [^*\\n]{1,600} "**"\n'
        f'speech ::= name ": \\"" [^"\\n ] [^"\\n]{{0,600}} "\\""\n'
        f'name ::= {names}\n'
        'note ::= "(" [^()\\n ] [^()\\n]{1,300} ")"\n'
    )


# ---------------------------------------------------------------------- user agency
# Narration must never decide what the player's character does, says, thinks or feels.
# This is a heuristic: it looks for the player (by name or as "you") as the subject of a main clause.
_ACT_VERBS = (
    "strain|strains|struggle|struggles|fight|fights|battle|battles|labor|labors|labour|labours|shiver|shivers|gasp|gasps|freeze|freezes|tense|tenses|clench|clenches|grip|grips|hold|holds|pause|pauses|wait|waits|move|moves|go|gos|come|comes|leave|leaves|enter|enters|lie|lies|smirk|smirks|frown|frowns|scowl|scowls|glare|glares|roll|rolls|snap|snaps|call|calls|tell|tells|promise|promises|admit|admits|apologize|apologizes|apologise|apologises|thank|thanks|cough|coughs|yawn|yawns|stretch|stretches|stumble|stumbles|fall|falls|rise|rises|jump|jumps|climb|climbs|wipe|wipes|touch|touches|brush|brushes|rub|rubs|squeeze|squeezes|shake|shakes|nudge|nudges|pat|pats|punch|punches|kick|kicks|lean|leans|crouch|crouches|straighten|straightens|clear|clears|bite|bites|chew|chews|drink|drinks|eat|eats|sip|sips|grimace|grimaces|scoff|scoffs|snort|snorts|chuckle|chuckles|giggle|giggles|groan|groans|growl|growls|hiss|hisses|yell|yells|scream|screams|sob|sobs|weep|weeps|pray|prays|notice|notices|consider|considers|recall|recalls|imagine|imagines|plan|plans|choose|chooses|obey|obeys|comply|complies|retreat|retreats|advance|advances|charge|charges|flee|flees|hurry|hurries|rush|rushes|stride|strides|march|marches|approach|approaches|sheathe|sheathes|unsheathe|unsheathes|catch|catches|throw|throws|toss|tosses|drop|drops|pick|picks|lift|lifts|place|places|put|puts|set|sets|close|closes|shut|shuts|slam|slams|knock|knocks|point|points|wave|waves|beckon|beckons|salute|salutes|clap|claps|cross|crosses|fold|folds|tilt|tilts|cock|cocks|bend|bends|duck|ducks|spin|spins|twist|twists|stagger|staggers|sway|sways|collapse|collapses|faint|faints|wake|wakes|sleep|sleeps|dream|dreams|blink|blinks|squint|squints|"
    "nod|nods|smile|smiles|grin|grins|laugh|laughs|sigh|sighs|shrug|shrugs|turn|turns|step|steps|walk|walks|run|runs|"
    "say|says|said|reply|replies|answer|answers|ask|asks|whisper|whispers|shout|shouts|mutter|mutters|murmur|murmurs|"
    "decide|decides|decided|agree|agrees|refuse|refuses|realize|realizes|realise|realises|think|thinks|thought|"
    "wonder|wonders|feel|feels|felt|hesitate|hesitates|blush|blushes|swallow|swallows|gulp|gulps|stammer|stammers|"
    "reach|reaches|grab|grabs|take|takes|took|draw|draws|raise|raises|lower|lowers|lunge|lunges|attack|attacks|strike|"
    "strikes|swing|swings|dodge|dodges|block|blocks|parry|parries|kneel|kneels|bow|bows|sit|sits|stand|stands|"
    "look|looks|glance|glances|stare|stares|watch|watches|follow|follows|open|opens|read|reads|hug|hugs|kiss|kisses|"
    "cry|cries|tremble|trembles|flinch|flinches|wince|winces|stiffen|stiffens|relax|relaxes|breathe|breathes|"
    "can't help|cannot help|find yourself|finds himself|finds herself|let out|lets out|begin|begins|start|starts|"
    "try|tries|manage|manages|pull|pulls|push|pushes|hand|hands|give|gives|accept|accepts|remember|remembers|"
    "know|knows|hope|hopes|want|wants|need|needs|love|loves|hate|hates|fear|fears|are\\s+(?:now\\s+)?(?:\\w+ing|"
    "afraid|scared|nervous|angry|happy|sad|embarrassed|ashamed|relieved|furious|tired)|is\\s+(?:now\\s+)?(?:\\w+ing|"
    "afraid|scared|nervous|angry|happy|sad|embarrassed|ashamed|relieved|furious|tired)|"
    "can feel|could feel|can't stop|cannot stop|"
    # common irregular past forms (regular -ed forms are matched separately)
    "drew|sat|stood|ran|went|came|left|held|fell|rose|threw|caught|struck|swung|spoke|told|gave|made|got|began|bit|"
    "hid|shook|woke|chose|froze|broke|kept|led|lay|knelt|leapt|leaped|slid|spun|stuck|swore|tore|wept|understood"
)
# A clause starts at the beginning, after sentence punctuation, after a comma, or after and/then/but.
_CLAUSE_START = r"(?:^|[.!?;:]\s+|,\s+(?:and\s+|but\s+|then\s+)?|\b(?:and|then|but)\s+)"
_INNER_PARTS = r"(?:heart|mind|chest|stomach|cheeks?|face|pulse|breath|thoughts?|hands?|knees?|throat|eyes)"
_INNER_VERBS = (r"(?:pounds?|pounded|races?|raced|flushe?s?|flushed|burns?|burned|tightens?|tightened|sinks?|sank|"
                r"drops?|dropped|flutters?|fluttered|trembles?|trembled|shakes?|shook|wanders?|wandered|drifts?|drifted|"
                r"catches|caught|goes|went|turns?|turned|reddens?|reddened|warms?|warmed|aches?|ached|clench(?:es|ed)?|"
                r"swims?|swam|spins?|spun|fills? with|filled with|well up|wells up|welled up|light up|lights up)")


def agency_patterns(player_name):
    pn = re.escape(player_name)
    subj = rf"(?:you|{pn})"
    return [
        # "You nod", "Hyun steps back", "Unable to stop himself, Hyun laughs", "Hyun walked", "you stepped back"
        re.compile(_CLAUSE_START + rf"{subj}\s+(?:\w+ly\s+)?(?:(?:{_ACT_VERBS})\b|(?!need|seed|feed|bleed|breed)"
                   rf"\w{{2,}}ed\b)", re.I),
        # inner states: "your heart pounds", "Hyun's thoughts drift", "his cheeks flush" (his/her: see writes_player)
        re.compile(rf"\b(?:your|his|her|{pn}'s)\s+(?:own\s+)?{_INNER_PARTS}\s+{_INNER_VERBS}\b", re.I),
        re.compile(r"\byou(?:'re| are) (?:thinking|feeling|wondering|deciding)\b", re.I),
        # "Hyun, exhausted, collapses" / "Hyun, ignoring the pain, keeps running"
        re.compile(_CLAUSE_START + rf"{subj},[^,.!?]{{1,40}},\s+(?:\w+ly\s+)?\w+(?:s|ed)\b", re.I),
        # an emotion acting on the player: "Fear grips you", "A wave of relief washes over Hyun"
        re.compile(rf"\b(?:fear|relief|dread|panic|shame|guilt|anger|rage|joy|warmth|sadness|grief|terror|longing|"
                   rf"embarrassment|pride|excitement)\b[^.!?]{{0,25}}\b(?:grips|seizes|fills|floods|washes over|"
                   rf"courses through|sweeps over|wells up in|rises in|settles over|overwhelms)\s+{subj}\b", re.I),
        re.compile(_CLAUSE_START + rf"{subj}\s+(?:can(?:'t|not)|could(?:n't| not)) (?:believe|help|stop|wait|"
                   rf"resist|bear)\b", re.I),
    ]


_INNER_PLAYER_ONLY = re.compile(r"\b(his|her)\s+", re.I)


def writes_player(text, player_name, *, other_names=()):
    """Return the matched phrase if this narration line writes the player's actions/thoughts/feelings, else ''.
    'his/her heart pounds' only counts when the line also names the player and no other character."""
    pats = agency_patterns(player_name)
    for i, p in enumerate(pats):
        m = p.search(text)
        if not m:
            continue
        if i == 1 and _INNER_PLAYER_ONLY.match(m.group(0)):
            if not _only_player_named(text, player_name, other_names):
                continue
        return m.group(0).strip()
    # "he/she" + action, when the player is the only person named in the line: "Hyun's endurance is tested as he
    # attempts the movement". With another character named, "he" is ambiguous and is left alone.
    # The pronoun must come AFTER the player's name in the same sentence, in a linked clause. A line that starts
    # with "He ..." usually continues about the NPC from the previous line ("**He glances at Hyun.**").
    if _only_player_named(text, player_name, other_names):
        m = re.search(rf"\b{re.escape(player_name)}\b[^.!?]*?(?:\b(?:as|while|when|and|then|but)\s+|,\s+)"
                      rf"(?:he|she|they)\s+(?:\w+ly\s+)?(?:(?:{_ACT_VERBS}|attempts?|tries)\b|"
                      rf"(?!need|seed|feed|bleed|breed)\w{{2,}}ed\b)", text, re.I)
        if m:
            return m.group(0)[m.group(0).lower().rfind(" he " if " he " in m.group(0).lower() else " "):].strip()
    return ""


def _only_player_named(text, player_name, other_names):
    mentions_player = re.search(rf"\b{re.escape(player_name)}\b", text)
    mentions_other = any(re.search(rf"\b{re.escape(n)}\b", text) for n in other_names)
    return bool(mentions_player) and not mentions_other


# ---------------------------------------------------------------------- lines and blocks
@dataclass
class Block:
    type: str            # "direction" | "speech" | "note"
    text: str
    name: str = ""
    character_id: str = ""
    speaker_kind: str = ""     # speech only: "character" or "extra" (an unnamed minor person such as "Guard")
    expression: str = ""       # speech only: neutral | happy | angry | sad (for the portrait; never changes the text)

    def to_dict(self):
        d = asdict(self)
        if self.type != "speech":            # directions and notes keep the Phase 2-3 shape
            d.pop("speaker_kind")
            d.pop("expression")
        else:
            d["speaker_kind"] = self.speaker_kind or "character"
            d["expression"] = self.expression or "neutral"
        return d


@dataclass
class LineCheck:
    ok: bool
    block: Block = None
    reason: str = ""


class LineValidator:
    def __init__(self, *, speakers, player_name, minors_present, recent_lines=(), side_note_only=False,
                 max_speakers=None, no_short_runs=False, content_level=None, extras=(), real_people=()):
        """speakers: dict short_name -> character_id for characters allowed to speak.
        content_level: none | mild | mature | explicit (content.level). Lines above it are rejected (and so written
        again). None keeps the Phase 2-3 behaviour (only the minors check), plus the hard rules.
        extras: role labels unnamed minor people may speak with ("Guard"); never the player or a cast name.
        real_people: names that must never appear in romantic or sexual content (config [content] real_people)."""
        self.speakers = dict(speakers)
        low = {n.lower() for n in self.speakers} | {(player_name or "").lower()}
        self.extras = [x for x in dict.fromkeys(extras or ()) if x and x.lower() not in low]
        self.level = content_level if content_level in MAX_ROMANCE else None
        if minors_present:
            self.level = "none"
        self.real_people = list(real_people or ())
        self._last_dir = ""             # the narration line just before (for expressions)
        self._last_speech = (None, None)  # (speaker, expression) of the line just before, when it was speech
        self.player = player_name
        self.minors = minors_present
        self.recent = {self._norm(l) for l in recent_lines if len(l) > 25}
        self.side_note_only = side_note_only
        self.notes = 0
        self.in_reply = set()
        self.max_speakers = max_speakers
        self.used_speakers = []
        self.prev_short = False
        self.no_short_runs = no_short_runs  # long replies: no two very short lines in a row

    def speaker_names(self):
        """Every label that may start a speech line: allowed characters plus extras (for the grammar)."""
        return list(self.speakers) + [x for x in self.extras if x not in self.speakers]

    def _content(self, blk):
        """'' when the line is within the content level and the hard rules, else the reason."""
        text = blk.text
        r = safety.romance_level(text)
        hard = safety.hard_violation(text, real_people=self.real_people)
        if hard:
            return f"content rule: {hard}"
        # A child named in the line itself (brought in by chat text, not by the definitions): at every level.
        if safety.romance_with_child(text):
            return "content rule: romantic or sexual content involving a child"
        if self.minors and safety.sexual_or_romantic(text):
            return "content rule: romantic or sexual content with a minor present"
        if self.level and r > MAX_ROMANCE[self.level] and not (self.level == "none" and r <= 1):
            return f"content rule: above the {self.level} content level"
        if r >= 2 and self.extras:
            if blk.type == "speech" and blk.speaker_kind == "extra":
                return "content rule: extras never take part in romance"
            if any(re.search(rf"\b{re.escape(x)}s?\b", text, re.I) for x in self.extras):
                return "content rule: extras never take part in romance"
        return ""

    @staticmethod
    def _norm(s):
        return re.sub(r"\W+", " ", s.lower()).strip()

    def check(self, line):
        line = line.strip()
        if not line:
            return LineCheck(True, None)
        if self.side_note_only:
            m = NOTE_RE.match(line)
            if not m:
                return LineCheck(False, reason="format")
            blk = Block("note", m.group(1).strip())
            bad = self._content(blk)        # the one () answer is checked like any other line
            return LineCheck(False, reason=bad) if bad else LineCheck(True, blk)
        if (m := DIRECTION_RE.match(line)):
            text = m.group(1).strip()
            if SPEECH_RE.match(text):
                return LineCheck(False, reason="format: speech written inside a direction")
            if text and not re.search(r"[.!?…\"'”)—-]$", text):
                return LineCheck(False, reason="narration stops mid-sentence")
            if text.startswith(("(", "[")) or META_RE.search(text):
                return LineCheck(False, reason="meta text (talks about the user, the scene or the writing)")
            hit = writes_player(text, self.player, other_names=self.speakers)
            if hit:
                return LineCheck(False, reason=f"writes the player's character: '{hit}'")
            if not text:
                return LineCheck(False, reason="empty line")
            blk = Block("direction", text)
        elif (m := SPEECH_RE.match(line)):
            name, text = m.group(1).strip(), m.group(2).strip()
            if not text or re.fullmatch(r"[A-Za-z' -]{1,30}:", text):
                return LineCheck(False, reason="empty line")
            if re.search(r"(?:^|\s)(?:" + "|".join(map(re.escape, self.speaker_names())) + r"):\s*$", text):
                return LineCheck(False, reason="format: a speaker label inside the speech")
            if name.lower() == self.player.lower():
                return LineCheck(False, reason="the player's character cannot be a speaker")
            if name in self.speakers:
                if self.max_speakers and name not in self.used_speakers and \
                        len(self.used_speakers) >= self.max_speakers:
                    # Too many different speakers: from now on only those who already spoke may speak (grammar too).
                    self.speakers = {n: self.speakers[n] for n in self.used_speakers}
                    return LineCheck(False, reason=f"more than {self.max_speakers} speakers in one reply")
                blk = Block("speech", text, name=name, character_id=self.speakers[name], speaker_kind="character")
            elif name in self.extras:
                blk = Block("speech", text, name=name, character_id="", speaker_kind="extra")
            else:
                return LineCheck(False, reason=f"unknown speaker '{name}'")
        elif (m := NOTE_RE.match(line)):
            self.notes += 1
            if self.notes > 1:
                return LineCheck(False, reason="more than one out-of-character line")
            note = m.group(1).strip()
            if not note.endswith("?") or META_RE.search(note):
                # In a story reply, () is only for really asking the user something (CLAUDE.md).
                return LineCheck(False, reason="out-of-character line that is not a real question")
            blk = Block("note", note)
        else:
            return LineCheck(False, reason="format")
        bad = self._content(blk)
        if bad:
            return LineCheck(False, reason=bad)
        key = self._norm(line)
        if key in self.recent:
            return LineCheck(False, reason="repeats an earlier line word for word")
        if key in self.in_reply:
            return LineCheck(False, reason="repeats a line from this reply")
        short = blk.type != "note" and len(re.findall(r"[A-Za-z']+", blk.text)) <= 3
        if short and self.prev_short and self.no_short_runs:
            return LineCheck(False, reason="two very short lines in a row (padding)")
        self.prev_short = short
        self.in_reply.add(key)
        if blk.type == "speech" and blk.speaker_kind == "character" and blk.name not in self.used_speakers:
            self.used_speakers.append(blk.name)
        if blk.type == "speech":
            prev_name, prev_expr = self._last_speech
            blk.expression = choose_expression(blk.text, [self._last_dir] if self._last_dir else [],
                                               prev_expr if prev_name == blk.name else None)
            self._last_speech, self._last_dir = (blk.name, blk.expression), ""
        elif blk.type == "direction":
            self._last_dir, self._last_speech = blk.text, (None, None)
        return LineCheck(True, blk)


def blocks_to_text(blocks):
    out = []
    for b in blocks:
        if b.type == "direction":
            out.append(f"**{b.text}**")
        elif b.type == "speech":
            out.append(f'{b.name}: "{b.text}"')
        else:
            out.append(f"({b.text})")
    return "\n".join(out)
