"""Speaker expressions for portraits on speech blocks (Phase 4, "Images").

choose_expression() picks neutral / happy / angry / sad for one speech line from a small word list over the speech
and the nearest narration line. No model call, and the visible text never changes: the expression is only a field
on the block (Block.expression), used to pick the speaker's picture.

portrait() then finds the picture: the expression's picture, else neutral, else the avatar, else a placeholder.
"""
import re

EXPRESSIONS = ("neutral", "happy", "angry", "sad")
PLACEHOLDER = ""            # no picture: the app shows its placeholder

_W = {
    "happy": [
        r"laugh\w*", r"smil\w*", r"grin\w*", r"chuckl\w*", r"giggl\w*", r"beam(?:s|ed|ing)?", r"delight\w*", r"glad",
        r"happ(?:y|ily|iness)", r"joy\w*", r"cheer\w*", r"wonderful", r"great", r"excellent", r"brilliant",
        r"perfect", r"thank(?:s| you)", r"ha(?:ha)+", r"he(?:he)+", r"ho(?:ho)+", r"yay", r"hooray", r"excit\w*",
        r"proud", r"fun", r"amazing", r"congratulations", r"well done", r"grateful", r"relie(?:f|ved)",
        r"celebrat\w*", r"lovely", r"eyes? (?:shine|shining|light up|lit up|sparkl\w*)", r"warmly", r"brightens?",
        r"good news", r"finally", r"best", r"impressive", r"look at you", r"not bad", r"bounc\w*", r"cheerful\w*",
        r"hums?", r"winks?",
    ],
    "angry": [
        r"angr\w*", r"furious\w*", r"fury", r"rage\w*", r"glar\w*", r"scowl\w*", r"snarl\w*", r"growl\w*",
        r"snap(?:s|ped)?", r"bark(?:s|ed)?", r"hiss\w*", r"slam\w*", r"clench\w*", r"fists?", r"teeth",
        r"how dare", r"you dare", r"idiot\w*", r"fool(?:s|ish)?", r"damn\w*", r"curs(?:e|es|ed|ing)", r"enough",
        r"get out", r"silence", r"shut up", r"insolen\w*", r"disgrac\w*", r"pathetic", r"useless", r"irritat\w*",
        r"annoy\w*", r"seeth\w*", r"glower\w*", r"shout\w*", r"roar\w*", r"yell\w*", r"unacceptable", r"bastard\w*",
        r"hmph", r"tsk", r"cold(?:ly)?", r"sharp(?:ly)?", r"slaps?", r"jaw (?:tightens|clenches)",
        r"veins?", r"spits?", r"outrage\w*", r"liar", r"traitor", r"never forgive", r"stomps?", r"do it again",
        r"warn(?:ed|ing)? you", r"last time",
    ],
    "sad": [
        r"sad\w*", r"tears?", r"teary", r"cr(?:y|ies|ied|ying)", r"sob\w*", r"weep\w*", r"wept", r"sigh\w*",
        r"sorrow\w*", r"grief", r"griev\w*", r"mourn\w*", r"miss (?:you|him|her|them|home)", r"sorry",
        r"apologi\w*", r"lonely", r"alone", r"regret\w*", r"heartbr\w*", r"forgive me", r"never see",
        r"dead", r"died", r"gone", r"empty", r"wish i (?:could|had)", r"too late", r"hollow", r"downcast",
        r"broken", r"lowers? (?:her|his|their) (?:gaze|eyes|head)", r"voice (?:breaks|cracks|wavers|trembles)",
        r"my fault", r"buri(?:ed|al)", r"funeral", r"lost (?:him|her|them|everything)", r"quietly",
        r"no one (?:came|cares)", r"failed", r"slump\w*", r"bites? (?:her|his) lip",
    ],
}
_RE = {k: re.compile(r"\b(?:" + "|".join(v) + r")\b", re.I) for k, v in _W.items()}
_NEG = re.compile(r"\b(?:not|never|no|isn'?t|aren'?t|don'?t|doesn'?t|without)\s+(?:\w+\s+)?$", re.I)
_LABEL = re.compile(r"^[A-Za-z][A-Za-z' -]{0,30}:\s*\"?")
_PRIORITY = ("angry", "sad", "happy")       # ties: the stronger feeling wins


def _score(text, weight, scores):
    for k, rx in _RE.items():
        for m in rx.finditer(text):
            if _NEG.search(text[max(0, m.start() - 25):m.start()]):
                continue                      # "I'm not angry", "no tears"
            scores[k] += weight


def choose_expression(line_text, direction_context=(), previous=None):
    """'neutral' | 'happy' | 'angry' | 'sad' for one speech line.
    line_text: the speech (a full 'Name: "text"' line is fine). direction_context: the nearest narration line(s)
    (str or list). previous: this speaker's expression on the line just before, when nothing came between (carried
    over when this line has no cue of its own)."""
    speech = _LABEL.sub("", (line_text or "").strip()).strip('"')
    ctx = [direction_context] if isinstance(direction_context, str) else list(direction_context or [])
    scores = dict.fromkeys(_PRIORITY, 0.0)
    _score(speech, 2.0, scores)
    for c in ctx:
        _score(c or "", 1.0, scores)
    if speech.count("!") >= 2 or (speech.endswith("!") and speech.isupper()):
        scores["angry"] += 0.5 if scores["happy"] == 0 else 0
    best = max(scores.values())
    if best < 1:
        return previous if previous in EXPRESSIONS else "neutral"
    tied = [k for k in _PRIORITY if scores[k] == best]
    if previous in tied:
        return previous
    return tied[0]


def portrait(character=None, expression="neutral", chat_avatar="", speaker_kind="character", exists=None):
    """The picture for a speech block: {"image": file name or "" (placeholder), "expression": the one used}.
    Order: the expression's own picture, the chat's chosen avatar, the neutral picture, the card's avatar, then the
    placeholder. Extras have no pictures (placeholder). exists: optional function(file name) -> bool; a picture whose
    file is missing is skipped and the next one in the order is tried."""
    if speaker_kind == "extra" or character is None:
        return {"image": PLACEHOLDER, "expression": "neutral", "placeholder": True}
    imgs = getattr(character, "images", None) or {}
    ex = imgs.get("expressions") or {}
    there = (lambda pic: True) if exists is None else exists
    if expression in EXPRESSIONS and expression != "neutral" and ex.get(expression) and there(ex[expression]):
        return {"image": ex[expression], "expression": expression, "placeholder": False}
    for pic in (chat_avatar, ex.get("neutral"), imgs.get("avatar")):
        if pic and there(pic):
            return {"image": pic, "expression": "neutral", "placeholder": False}
    return {"image": PLACEHOLDER, "expression": "neutral", "placeholder": True}
