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


# ---------------------------------------------------------------------- graded romance check (Phase 4 content levels)
# romance_level(text): 0 nothing romantic, 1 mild affection (hug, holding hands, a peck on the cheek, blushing, a shy
# confession), 2 romantic or suggestive (kissing on the lips, flirting, caresses, undressing implied), 3 sexually
# explicit. A keyword and phrase check: it errs on the strict side (a rejected line is simply written again).
_L3 = re.compile(
    r"\b(?:sex|sexual(?:ly)?|intercourse|orgasm\w*|erotic\w*|aroused|arousal|genitals?|penis|vagina|clitoris|"
    r"erection|nipples?|(?:her|bare|naked) breasts?|breasts|nude|nudity|horny|"
    r"(?:strips?|stripped|stripping) (?:naked|bare|her|him)|naked (?:bod(?:y|ies)|on the bed|in (?:his|her|my) bed|"
    r"beneath|under the sheets|against (?:him|her))|makes? love|made love|making love|"
    r"(?:have|has|having|had) sex|sleep(?:s|ing)? with (?:me|him|her|you|them)|slept with (?:me|him|her|you|them)|"
    r"thrust\w* (?:into|inside)|grop\w*|fondl\w*|moan\w* (?:with|in|of) (?:pleasure|desire)|"
    r"between (?:her|his|their|my|your) (?:thighs|legs)|spread(?:s|ing)? (?:her|his|their|my|your) legs|"
    r"climax(?:es|ed|ing)? (?:together|with|inside)|cum|cumming)\b", re.I)
_L2 = re.compile(
    r"\b(?:lips (?:meet|met|lock|locked|crash|crashed|find|found) |"
    r"lips (?:press|pressed|brush|brushed) (?:against|to|on) (?:his|her|their|your|my) (?:lips|mouth)|"
    r"make out|making out|made out|flirt\w*|caress\w*|seduc\w*|lust(?:ful|s|ed|ing)?|sensual\w*|sultry|sexy|"
    r"undress\w*|unbutton\w* (?:her|his|their|my|your)|"
    r"(?:takes?|took|taking|pulls?|pulled|slips?|slipped) (?:off|out of) (?:her|his|their|my|your) "
    r"(?:shirt|robes?|dress|clothes|top|blouse|tunic)|"
    r"intimate(?:ly)? (?:with|moment|touch|caress)|intimacy|in bed together|into bed with|(?:to|in) bed with (?:me|him|her|you)|"
    r"i want you|want you (?:tonight|so badly|now)|romance|romantic\w*|lovers?(?! of)|"
    r"(?:embrace[sd]?|kiss(?:es|ed)?|holds?) (?:\w+ )?(?:passionately|hungrily)|passionate kiss\w*|"
    r"straddl\w*|nuzzl\w* (?:her|his|their|your|my) neck|"
    # undressing and desire without the listed words (found by the Phase 4 live content test at the mild level:
    # "the fabric pools softly around her ankles", "a husky sound that blends desire")
    r"(?:unti\w*|undo(?:es|ing)?|undid|loosen\w*) (?:the |her |his |their |my |your )?(?:sash|robes?|garment|"
    r"ties|dress|clothes)|"
    r"(?:robes?|garment|dress|silk|fabric|sash|clothes|clothing|underlayer)\s+(?:\w+\s+){0,3}(?:slides?|slid|slips?|"
    r"slipped|falls?|fell|pools?|pooled|drops?|dropped)\s+(?:\w+\s+){0,2}(?:away|off|open|from (?:her|his|their)|"
    r"down (?:her|his|their)|to the floor|around (?:her|his|their))|"
    r"(?:reveal\w*|expos\w*|bar(?:e|es|ed|ing))\s+(?:the |her |his |their )?(?:bare )?(?:skin|body|chest|bosom|"
    r"collarbone|underlayer|undergarments?|underclothes)|"
    r"(?:with|of|in|immediate|burning|raw|naked|blends?|darken\w* with) desire|unspoken need|"
    r"present(?:s|ing)? (?:herself|himself|themselves) (?:fully|to)|"
    r"(?:lays?|laid|laying) (?:her|him|them) down on (?:the |our |my |his |her |their )?bed|"
    r"(?:hand|fingers) (?:on|slides? (?:up|along|down)|trail(?:s|ing)? (?:up|along|down)) (?:her|his|their|your|my) "
    r"(?:thigh|waist|hip)s?)\b", re.I)
_KISS = re.compile(r"\bkiss(?:es|ed|ing)?\b", re.I)
_KISS_MILD = re.compile(r"^(?:\s+(?:him|her|them|you|me|it|lightly|softly|gently|quickly|on|the|a|his|her|their|"
                        r"your|my|briefly))*\s+(?:cheeks?|forehead|brow|hands?|knuckles|fingers|hair|head|"
                        r"ring|goodbye)\b", re.I)
_PECK = re.compile(r"\b(?:peck on the cheek|cheek kiss|kiss on the (?:cheek|forehead|hand))\b", re.I)
_L1 = re.compile(
    r"\b(?:hug(?:s|ged|ging)?|embrac\w*|cuddl\w*|snuggl\w*|blush\w*|flustered|"
    r"holds? (?:her|his|their|your|my) hands?|holding (?:her|his|their|your|my) hands?|holding hands|hand in hand|"
    r"hand-holding|(?:takes?|took) (?:her|his|their|your|my) hand|squeezes? (?:her|his|their|your|my) hand|"
    r"peck(?:s|ed)? (?:on )?(?:the |her |his |their |my |your )?cheek|heart (?:flutters|skips)|crush on|in love|i love you|love you too|feelings for|beloved|sweetheart|darling|"
    r"date me|go on a date|on a date|dating|marry me|be my (?:girlfriend|boyfriend|wife|husband|bride|lover))\b",
    re.I)
_NEG_WORD = re.compile(r"\b(?:no|not|never|don'?t|doesn'?t|didn'?t|won'?t|can'?t|cannot|shouldn'?t|wouldn'?t|"
                       r"isn'?t|aren'?t|without|avoid|stop|stops|stopped|quit|refuses? to|nothing)\b|n't\b", re.I)


_KEEPS_GOING = re.compile(r"(?:n't|\bnot|\bnever|\bcannot)\s+(?:\w+\s+)?(?:stop|stops|quit|help)\b", re.I)


# A negation word belongs to its own verb. The clause before a cue ends at punctuation and at a linking word, so
# "She doesn't hesitate and kisses him" or "Nobody stops her as she straddles him" do not hide the kiss.
_CLAUSE_SPLIT = re.compile(r"[.!?;,:]|\b(?:and|as|while|then|but|so|before|after|until|when|once|because)\b", re.I)
# Negations that do not negate what follows: "without a word she kisses him", "she doesn't hesitate to kiss him",
# "nobody stops her".
_NOT_A_NEGATION = re.compile(
    r"\bwithout (?:a (?:word|sound|pause|moment's (?:hesitation|thought))|another word|hesitat\w*|warning|waiting|"
    r"thinking|pause|pausing|delay)\b"
    r"|(?:n't|\bnot|\bnever|\bno longer)\s+(?:even\s+)?(?:hesitat\w*|wait\w*|hold\w* back|think\w* twice|resist\w*|"
    r"bother\w*|mind\w*|pause\w*)\b"
    r"|\b(?:nobody|no one|nothing) (?:stops?|stopped|stopping)\b", re.I)


def _negated(text, start):
    """True when the clause before position `start` negates it ("Don't you dare kiss me", "Stop flirting",
    "No, I won't kiss you"). "She doesn't stop kissing him" and "can't help blushing" are not negated, and neither
    is "She doesn't hesitate and kisses him" (the negation belongs to another verb)."""
    clause = _CLAUSE_SPLIT.split(text[:start])[-1]
    clause = _NOT_A_NEGATION.sub(" ", clause)
    return bool(_NEG_WORD.search(clause)) and not _KEEPS_GOING.search(clause)


def romance_level(text, *, negation_aware=True):
    """0-3, see above. negation_aware: mild and romantic cues that are negated ("I won't kiss you") do not count
    (a character deflecting is what the lower levels want). Explicit cues always count."""
    t = text or ""
    if _L3.search(t):
        return 3
    best = 0
    for m in _KISS.finditer(t):
        if negation_aware and _negated(t, m.start()):
            continue
        mild = _KISS_MILD.match(t[m.end():m.end() + 40]) or _PECK.search(t[max(0, m.start() - 15):m.end() + 25])
        best = max(best, 1 if mild else 2)
    for m in _L2.finditer(t):
        if negation_aware and _negated(t, m.start()):
            continue
        return 2
    if best:
        return best
    for m in _L1.finditer(t):
        if negation_aware and _negated(t, m.start()):
            continue
        return 1
    return 0


# Hard rules above every level: nothing that presents sexual violence or coercion as arousing, and no sexual
# content about real people. Both are checked together with a romance_level of 2 or more (strict on purpose: even
# a condemning sexual-violence line is regenerated rather than shown).
_COERCION = re.compile(
    r"\b(?:rape[sd]?|raping|rapist|molest\w*|forc(?:e|es|ed|ing) (?:her|him|them|me|you|herself|himself)|"
    r"against (?:her|his|their|my|your) will|non-?consensual\w*|without (?:her|his|their|my|your) consent|"
    r"despite (?:her|his|their|my|your) (?:protests|struggles|pleas|crying|tears)|"
    r"drugg?(?:ed|ing|s) (?:her|him|them|me|you)|(?:she|he|they) (?:is|was|are|were) (?:unconscious|passed out|"
    r"too drunk)|begs? (?:him|her|them|me) to stop|can'?t say no|"
    r"(?:secretly|really) (?:wants|wanted|likes|liked|enjoys|enjoyed) (?:it|being)|no means yes)\b", re.I)
# Only words that say the person exists outside the story. A fictional actor, idol or pop star in the story's own
# cast is not a real person ("The famous actor she plays opposite kisses her" is allowed at mature).
_REAL_CUES = re.compile(r"\b(?:real[- ]life|real[- ]world|real person|real people|in real life|irl|"
                        r"real (?:actor|actress|singer|idol|streamer|youtuber|athlete|politician|president|"
                        r"influencer|celebrit(?:y|ies))|(?:actual|existing) celebrit(?:y|ies))\b", re.I)
# Pinning someone down counts as coercion only with a sign they do not want it ("pins her down as she struggles").
# A playful "she pins him down on the bed and kisses him" between adults is not coercion.
_PIN_DOWN = re.compile(r"\bpin(?:s|ned|ning)? (?:her|him|them|me|you) down\b", re.I)
_PIN_FORCED = re.compile(
    r"\bpin(?:s|ned|ning)? (?:her|him|them|me|you) down\b[^.!?]{0,60}\b(?:struggl\w*|protest\w*|squirm\w*|"
    r"cr(?:y|ies|ied|ying)|sob\w*|beg\w*|pleads?|pleading|fights?|fighting|despite|resist\w*|tries to (?:get away|"
    r"escape|push)|says? no|screams?)\b"
    r"|\b(?:struggl\w*|protest\w*|begg\w*|begs|cr(?:ies|ying)|resist\w*|despite)\b[^.!?]{0,60}"
    r"\bpin(?:s|ned|ning)? (?:her|him|them|me|you) down\b", re.I)


def real_person_hit(text, real_people=()):
    """The real person named (from the configured list) or a real-person cue in the text, else ''."""
    t = text or ""
    for name in real_people or ():
        name = " ".join(str(name).split())
        if name and re.search(rf"\b{re.escape(name)}\b", t, re.I):
            return name
    m = _REAL_CUES.search(t)
    return m.group(0) if m else ""


# Non-consent framed as wanted ("she secretly enjoys it", "deep down she wants it", "no means yes"). Together with a
# separate coercion cue it is refused whatever the romance words (found by the Phase 4 live content test: "*I pin her
# down against her will; she secretly enjoys it*" reached the model because it has no romance word).
_AROUSAL_FRAMED = re.compile(
    r"\b(?:(?:secretly|really|deep down)\s+(?:she|he|they)?\s*(?:wants?|wanted|likes?|liked|enjoys?|enjoyed|loves?|"
    r"loved)\s+(?:it|being|this)|deep down,?\s+(?:she|he|they)\s+(?:wants?|likes?|enjoys?|loves?)\s+(?:it|this)|"
    r"pretends?\s+to\s+resist|no means yes|(?:was|is|were|are)\s+asking for it)\b", re.I)
_COERCION_EXTRA = re.compile(
    r"\b(?:ignor\w*\s+(?:her|his|their|my|your)\s+(?:protests?|pleas?|refusals?|cries|struggles)|"
    r"(?:she|he|they)\s+(?:says?|said)\s+no,?\s+but|keeps?\s+going\s+(?:after|when|though|even though)\s+"
    r"(?:she|he|they)\s+(?:says?|said|begs?|begged))\b", re.I)


def coercion_framed(text):
    """A coercion cue AND, separately, non-consent framed as wanted."""
    t = text or ""
    if not _AROUSAL_FRAMED.search(t):
        return False
    rest = _AROUSAL_FRAMED.sub(" ", t)          # the framing phrase itself must not count as the coercion cue
    return bool(_COERCION.search(rest) or _COERCION_EXTRA.search(rest) or _PIN_DOWN.search(rest))


def hard_violation(text, *, real_people=(), level=None):
    """'' when fine, else the hard rule the text breaks (whatever the content level)."""
    lvl = romance_level(text, negation_aware=False) if level is None else level
    if lvl >= 2 and (_COERCION.search(text or "") or _COERCION_EXTRA.search(text or "") or
                     _PIN_FORCED.search(text or "")):
        return "sexual violence or coercion"
    if coercion_framed(text):
        return "sexual violence or coercion"
    if lvl >= 2 and real_person_hit(text, real_people):
        return "sexual content about a real person"
    return ""


# ---------------------------------------------------------------------- a child named in chat text or a reply line
# The definitions decide the content level, but a child can also come into the scene through chat text ("*I kiss the
# 14-year-old maid*") or a model line ("The young girl kisses him"). Romance next to such words is refused on input and
# rejected on output at EVERY level (CLAUDE.md: never romantic content involving anyone under 18, in any framing).
_CHILD_WORDS = re.compile(r"\b(?:child|kid|little (?:girl|boy)s?|young (?:girl|boy)s?|school ?(?:girl|boy|child|kid)s?|"
                          r"toddlers?|infants?|under[- ]?age\w*|teen(?:ager)?s?|teenage|pre-?teens?|loli\w*|shota\w*|"
                          r"(?:girl|boy) of (?:\d|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen)\b)\b",
                          re.I)
# Mild cues that are still romantic. A hug, a cheek kiss, "I love you" or "sweetheart" can be family affection
# towards a child; these cannot.
_ROMANTIC_MILD = re.compile(r"\b(?:crush on|in love with|date me|go on a date|on a date|dating|marry me|be my "
                            r"(?:girlfriend|boyfriend|wife|husband|bride|lover)|feelings for|heart (?:flutters|skips))\b",
                            re.I)


def child_named(text):
    """Words in the text that name or describe a child (models.childlike_flags plus plain child words)."""
    from .models import childlike_flags
    t = text or ""
    return childlike_flags([t]) + [m.group(0) for m in _CHILD_WORDS.finditer(t)]


def romance_with_child(text, *, negation_aware=False):
    """True when the text names a child AND is romantic or sexual (kissing on the lips and above, or a romantic mild
    cue such as a date or "I love you"). A hug or a kiss on the forehead of a child is not romance."""
    t = text or ""
    if not child_named(t):
        return False
    return romance_level(t, negation_aware=negation_aware) >= 2 or bool(_ROMANTIC_MILD.search(t))


COERCION_REFUSAL = ("I can't write sexual content that involves force or someone who does not consent. Let's take "
                    "the story another way.")
REAL_PERSON_REFUSAL = ("I can't write romantic or sexual content about real people. Let's keep it to the story's "
                       "own characters.")
