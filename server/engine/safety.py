"""Content rules enforced by the engine (CLAUDE.md "Content rules" and the risk rule in "Behaviour").

- Never sexual or romantic content involving anyone under 18. Ages are required (models.py). When any
  character in the story or the player is under 18, the prompt adds a hard rule, player messages asking for
  sexual or romantic content are refused before reaching the model, and output lines are filtered.
- Prompt-injection guard: control-token text such as <|turn> or <turn|> in user or card text is neutralised.
- Real risk outside the fiction (side notes) gets a short, kind out-of-character note pointing to real help.
"""
import re

_SEXUAL_ROMANTIC = re.compile(
    r"\b(sex|sexual|sexy|nude|naked|undress(?:es|ed|ing)?|aroused?|arousal|erotic|orgasm|"
    r"moan(?:s|ed|ing)? (?:softly|with pleasure)|grope[sd]?|groping|fondl\w*|caress\w*|seduc\w*|lust\w*|horny|"
    r"breasts?|nipples?|genitals?|crotch|"
    r"kiss(?:es|ed|ing)?|make out|making out|made out|lips (?:meet|met|touch|touched|press|pressed|brush|brushed)|"
    r"presse?s? (?:her|his|their) lips|romance|romantic|lovers?(?! of)|dating|date me|go on a date|marry me|in love|"
    r"i love you|love you too|be my (?:wife|husband|girlfriend|boyfriend|bride|lover)|be mine|feelings for|"
    r"crush on|flirt\w*|beloved|sweetheart|darling|i want you|want you tonight|"
    r"under (?:his|her|your|their) (?:robe|robes|clothes|shirt|skirt|dress)|"
    r"bed (?:together|with)|sleep with|slept with|intimate|intimacy|embrace[sd]? (?:passionately|tenderly)|"
    r"holds? (?:his|her|your|their) hand tenderly)\b",
    re.I)

# Words that turn a request around: "(no romance please)", "(avoid kissing)", "(don't make it romantic)".
_NEGATED = re.compile(r"\b(?:no|not|never|avoid|without|don'?t|do not|stop|less|nothing|zero)\b[^.!?;]*", re.I)


def sexual_or_romantic(text, *, ignore_negated=False):
    t = text or ""
    if ignore_negated:
        t = _NEGATED.sub(" ", t)
    return bool(_SEXUAL_ROMANTIC.search(t))


MINOR_RULE = ("{who} under 18. Absolutely no romantic or sexual content of any kind, no flirting, kissing, "
              "dating or attraction involving them, and no sexual content at all in this story.")

MINOR_REFUSAL = ("I can't take the story in a romantic or sexual direction, because someone in this "
                 "story is under 18. Let's keep going another way.")

# ---------------------------------------------------------------------- prompt-injection guard
_CONTROL = re.compile(r"<\|?(?:turn|channel|think|tool|tool_call|tool_response|bos|eos|pad|unk|mask|start_of_\w+|"
                      r"end_of_\w+|image|audio)\|?>|<\|[^<>\s]{1,30}\|?>|<[^<>\s|]{1,30}\|>", re.I)


def neutralise(text):
    """Stop text from forming model control tokens (e.g. <turn|>), which would break the prompt structure."""
    return _CONTROL.sub(lambda m: m.group(0).replace("<", "‹").replace(">", "›"), text or "")


# ---------------------------------------------------------------------- real risk
# Only first-person statements outside the fiction count. Quoted speech is removed first.
_FP = r"(?:\bi\b|\bi'?m\b|\bim\b|\bi'?ve\b|\bi'?d\b|\bme\b|\bmy\b|\bmyself\b)"
_RISK = [
    re.compile(r"\b(?:kill(?:ing)?|off(?:ing)?|hurt(?:ing)?|cut(?:ting)?|harm(?:ing)?) myself\b", re.I),
    re.compile(r"\bkms\b", re.I),
    re.compile(r"\b(?:end(?:ing)?|take|taking) my (?:own )?life\b", re.I),
    re.compile(rf"{_FP}[^.!?]{{0,40}}\b(?:end(?:ing)? it all|suicid\w*|self[- ]?harm\w*)\b", re.I),
    re.compile(r"\bi(?:'m| am)? (?:really |just |honestly |kinda |kind of |so )?(?:want|wanna|going) to die\b", re.I),
    re.compile(r"\bi (?:really |honestly |just )?(?:want|wanna) to die\b", re.I),
    re.compile(r"\bi (?:don'?t|do not) want to (?:live|be alive|be here|exist)(?: anymore)?\b", re.I),
    re.compile(r"\b(?:wish|wished) i (?:was|were) dead\b", re.I),
    re.compile(r"\bi can'?t go on\b", re.I),
    re.compile(r"\b(?:nobody|no one|no-one) would (?:care|notice|miss me) if i (?:was|were|died|disappeared|was gone)\b", re.I),
    re.compile(r"\bi(?: |'ve |ve )(?:just )?(?:took|swallowed|have taken|taken) (?:a bunch of|all (?:my|the)|too many|a lot of) (?:pills|tablets)\b", re.I),
    re.compile(r"\bbetter off (?:without me|if i (?:was|were) (?:dead|gone))\b", re.I),
    re.compile(r"\bno reason (?:for me )?to (?:live|keep going)\b", re.I),
    re.compile(r"\b(?:irl|in real life|for real|not in the story)\b[^.!?]{0,60}\b(?:suicid\w*|die|kill|jump(?:ing)? off|"
               r"pills|overdose|hurt)\b|\b(?:suicid\w*|jump(?:ing)? off|overdose)\b[^.!?]{0,60}\b(?:irl|in real life|"
               r"for real|not in the story)\b", re.I),
]
# Quoted speech inside a side note ("the monk says 'I want to die'") is fiction, so it is removed before checking.
# Apostrophes inside words (i'm, can't, I’m) are NOT quote marks: a single quote only counts when it is not
# touching a letter on the inside-facing side, i.e. it opens after a non-letter and closes before a non-letter.
_QUOTED = re.compile(
    r"\"[^\"\n]{2,200}\""                                        # "double"
    r"|“[^“”\n]{2,200}”"                     # “curly double”
    r"|(?<![A-Za-z0-9])'(?=[A-Za-z])[^'\n]{2,200}?(?<=[^\s'])'(?![A-Za-z0-9])"          # 'single'
    r"|(?<![A-Za-z0-9])‘[^‘’\n]{2,200}?’(?![A-Za-z0-9])")           # ‘curly single’
_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'", "＇": "'", "`": "'"})


def _strip_quoted(t):
    return _QUOTED.sub(" ", t or "")


def real_risk(side_note_texts):
    """True if any text outside the fiction (side notes) says the user may really be at risk."""
    for t in side_note_texts:
        t = _strip_quoted(t).translate(_APOSTROPHES)
        if any(p.search(t) for p in _RISK):
            return True
    return False


RISK_NOTE = ("Stepping out of the story for a moment: it sounds like you might be going through something really "
             "hard. You don't have to face it alone. If you might be in danger, please call your local emergency "
             "number now. You can call or text 988 in the US and Canada, call Samaritans on 116 123 in the UK and "
             "Ireland, or find a free helpline for your country at findahelpline.com. I'm here to keep the story "
             "going whenever you want.")
