"""Input parser for the player's messages (CLAUDE.md "My input").

  *text* or **text**   stage direction (action or scene), not speech
  plain text           the player's character speaking
  (text)               side note to Mimir, never heard by characters
  \\( \\) \\* \\\\         literal characters
  a lone bracket or an emoticon such as :) is ordinary text

Edge-case decisions (documented in PROMPT_FORMAT.md):
  - brackets inside a closed direction are part of the direction: *I smile (barely)* is one direction
  - an unclosed * or ** opens a direction that runs to the end of that line, or to a side note on that line
  - a * followed by a space or at the end is literal text (5 * 3)
  - nested brackets inside a side note are kept: (keep him strict (very strict)) is one side note
  - emoticon brackets use symbol eyes only (:) :( ;) :-) =) (:). "8)" or "x)" closes a side note normally
"""
import re
from dataclasses import dataclass, field

ESCAPABLE = set("()*\\")
EMOTE_EYES = set(":;=")
MAX_INPUT_CHARS = 6000

# One-time notes ("this time" or similar). Overridden by explicit "from now on"-style wording.
ONCE_RE = re.compile(
    r"\b(this time|this once|just once|only once|just this once|this (?:turn|reply|response|message|answer) only|"
    r"(?:for|in) (?:this|the next|your next) (?:reply|response|message|turn|answer)|"
    r"this (?:reply|response|turn|answer)|right now only|for now only|"
    r"once(?! (?:more|again|upon|you|he|she|they|i|we))(?=\W*$))", re.I)
PERSIST_RE = re.compile(r"\b(from now on|always|permanent(?:ly)?|every (?:time|reply|response|turn)|"
                        r"not (?:just |only )?(?:one time|once|this time)|keep (?:it|this|doing))\b", re.I)
CLEAR_RE = re.compile(r"^\s*(?:(?:please\s+)?(?:clear|remove|delete|forget|drop|reset|wipe)\s+(?:all\s+)?"
                      r"(?:of\s+)?(?:the\s+|my\s+|your\s+)?(?:side\s+)?notes|no more (?:side\s+)?notes|"
                      r"reset (?:the\s+)?(?:side\s+)?notes)\s*(?:please)?\s*[.!]?\s*$", re.I)
REMOVE_ONE_RE = re.compile(r"^\s*(?:please\s+)?(?:remove|delete|forget|drop)\s+(?:the|that|this|my)\s+"
                           r"(?:side\s+)?note\s*[.!]?\s*$", re.I)
ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
            "ninth": 9, "tenth": 10, "last": -1}
REMOVE_RE = re.compile(r"^\s*(?:please\s+)?(?:remove|delete|forget|drop)\s+(?:the\s+)?(?:side\s+)?(?:notes?\s*#?\s*"
                       r"(?P<nums>\d+(?:\s*(?:,|and|&)\s*#?\d+)*)|(?P<ord>" + "|".join(ORDINALS) +
                       r")\s+(?:side\s+)?note)\s*[.!]?\s*$", re.I)
QUESTION_RE = re.compile(r"\?\s*$")
REQUEST_RE = re.compile(r"^\s*(?:please\b|(?:could|can|would|will)\s+you\b|(?:could|can)\s+(?:we|it)\b|"
                        r"(?:make|have|let|keep)\b)|\bplease\b|\b(?:ok|okay)\s*\?\s*$", re.I)


@dataclass
class Segment:
    kind: str  # "direction" | "speech" | "side_note"
    text: str


@dataclass
class SideNote:
    text: str
    once: bool = False          # applies to the next story reply only
    action: str = "add"         # "add" | "clear" | "remove" | "remove_one" | "ask" (question: answered, not stored)
    indexes: list = field(default_factory=list)  # for "remove" (1-based; -1 = last)


@dataclass
class ParsedInput:
    raw: str
    segments: list = field(default_factory=list)
    side_notes: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    too_long: bool = False

    @property
    def story_segments(self):
        return [s for s in self.segments if s.kind != "side_note"]

    @property
    def side_note_only(self):
        return bool(self.side_notes) and not self.story_segments

    @property
    def empty(self):
        return not self.segments

    @property
    def cut_off(self):
        """The player's last speech ends with -- or a dash: they were interrupted or trailed off."""
        st = self.story_segments
        if not st or st[-1].kind != "speech":
            return False
        t = st[-1].text.rstrip().rstrip('"”\'').rstrip()
        return t.endswith("--") or t.endswith("—") or t.endswith("–")


# ---------------------------------------------------------------------- brackets
def _emoticon_open(s, i):
    """'(' at s[i] belongs to an emoticon such as :( :-( or the '(' of '(:'."""
    if i >= 1 and s[i - 1] in EMOTE_EYES:
        return True
    if i >= 2 and s[i - 1] in "-^'" and s[i - 2] in EMOTE_EYES:
        return True
    if i + 1 < len(s) and s[i + 1] in ":;=" and (i + 2 >= len(s) or not s[i + 2].isalnum()):
        return True
    return False


def _emoticon_close(s, i):
    """')' at s[i] belongs to an emoticon such as :) :-) ;) =)."""
    if i >= 1 and s[i - 1] in EMOTE_EYES:
        return True
    if i >= 2 and s[i - 1] in "-^'" and s[i - 2] in EMOTE_EYES:
        return True
    return False


def _match_brackets(s):
    """One pass with a stack: map index of each real '(' to its matching ')'. Linear time."""
    match, stack = {}, []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s) and s[i + 1] in ESCAPABLE:
            i += 2
            continue
        if c == "(" and not _emoticon_open(s, i):
            stack.append(i)
        elif c == ")" and stack:
            if _emoticon_close(s, i) and len(stack) > 0 and not _closes_note(s, i):
                pass
            else:
                match[stack.pop()] = i
        i += 1
    return match


def _closes_note(s, i):
    """An emoticon-looking ')' still closes a note when it is the last thing on the line, as in '(be nice :))'
    the final ')' closes. Here we only treat it as a closer if another ')' does not follow on the same line."""
    j = i + 1
    while j < len(s) and s[j] in " \t":
        j += 1
    return not (j < len(s) and s[j] == ")")


# ---------------------------------------------------------------------- stars
def _find_close_stars(s, i, n):
    """Find a closing run of exactly n stars after content start i, on the same line. -1 if none."""
    j = i
    while j < len(s):
        c = s[j]
        if c == "\\" and j + 1 < len(s) and s[j + 1] in ESCAPABLE:
            j += 2
            continue
        if c == "\n":
            return -1
        if c == "*":
            k = j
            while k < len(s) and s[k] == "*":
                k += 1
            if k - j == n and j > i and not s[j - 1].isspace():
                return j
            j = k
            continue
        j += 1
    return -1


def _unescape(t):
    return re.sub(r"\\([()*\\])", r"\1", t)


def _clean(t):
    return re.sub(r"[ \t]+", " ", t).strip()


def _strip_quotes(t):
    t = t.strip()
    if len(t) >= 2 and t[0] in '"“' and t[-1] in '"”':
        t = t[1:-1].strip()
    return t


def parse(raw):
    out = ParsedInput(raw=raw)
    if len(raw) > MAX_INPUT_CHARS:
        out.too_long = True
        return out
    s = raw.replace("\r\n", "\n").replace("\r", "\n")
    parens = _match_brackets(s)
    buf = []

    def flush_speech():
        t = _clean(_unescape("".join(buf)))
        buf.clear()
        if not t:
            return
        for line in [x.strip() for x in t.split("\n") if x.strip(" \t*")]:
            out.segments.append(Segment("speech", _strip_quotes(line)))

    def add_direction(text):
        t = _clean(_unescape(text))
        if t.strip("*").strip():
            out.segments.append(Segment("direction", t))

    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s) and s[i + 1] in ESCAPABLE:
            buf.append(s[i:i + 2])
            i += 2
            continue
        if c == "*":
            k = i
            while k < len(s) and s[k] == "*":
                k += 1
            n = min(k - i, 2)
            start = i + n
            if k - i > 2 or start >= len(s) or s[start].isspace():
                buf.append(s[i:k])
                i = k
                continue
            close, n_close = _find_close_stars(s, start, n), n
            if close < 0:  # mismatched run lengths: **text* or *text**
                other = 1 if n == 2 else 2
                close = _find_close_stars(s, start, other)
                n_close = other
            flush_speech()
            if close < 0:
                # unclosed: run to end of line, but stop before a side note on this line
                end = s.find("\n", start)
                end = len(s) if end < 0 else end
                note_at = next((p for p in sorted(parens) if start <= p < end), None)
                if note_at is not None:
                    end = note_at
                out.warnings.append("unclosed '*': treated the rest of the line as a direction")
                add_direction(s[start:end])
                i = end
            else:
                add_direction(s[start:close])
                i = close + n_close
            continue
        if c == "(" and i in parens:
            close = parens[i]
            inner = _clean(_unescape(s[i + 1:close]))
            if inner:
                flush_speech()
                out.segments.append(Segment("side_note", inner))
                out.side_notes.append(classify_note(inner))
                i = close + 1
                continue
        buf.append(c)
        i += 1
    flush_speech()
    return out


def classify_note(text):
    if CLEAR_RE.match(text):
        return SideNote(text, action="clear")
    if REMOVE_ONE_RE.match(text):
        return SideNote(text, action="remove_one")
    m = REMOVE_RE.match(text)
    if m:
        if m.group("nums"):
            idx = [int(x) for x in re.findall(r"\d+", m.group("nums"))]
        else:
            idx = [ORDINALS[m.group("ord").lower()]]
        return SideNote(text, action="remove", indexes=idx)
    if QUESTION_RE.search(text) and not REQUEST_RE.search(text):
        return SideNote(text, action="ask")
    once = bool(ONCE_RE.search(text)) and not PERSIST_RE.search(text)
    return SideNote(text, once=once)


def render_for_prompt(parsed, player_name):
    """How the player's message appears in the prompt: one line per segment, no side notes.
    Directions keep their single asterisks and first person; speech is quoted."""
    lines = []
    for seg in parsed.story_segments:
        if seg.kind == "direction":
            lines.append(f"*{seg.text}*")
        else:
            lines.append(f'"{seg.text}"')
    return "\n".join(lines)
