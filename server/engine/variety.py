"""Reply variety for story mode: who speaks, overused phrases, reply openings.

The base model tends to let every character speak every turn in a fixed order, with the same catchphrases.
These helpers let the engine steer that, and are all switchable in config.toml [quality].
"""
import re
from collections import Counter

# Words for how the player may address someone by their role (story.json player_roles), e.g. "Master" -> teacher.
ROLE_WORDS = {
    "teacher": ["master", "teacher", "sifu", "shifu", "sir"],
    "master": ["master", "sifu", "shifu"],
    "elder": ["elder"],
    "junior sister": ["junior sister", "little sister", "sister", "shimei"],
    "senior sister": ["senior sister", "sister", "shijie"],
    "junior brother": ["junior brother", "little brother", "shidi"],
    "senior brother": ["senior brother", "brother", "shixiong"],
}
GROUP_WORDS = re.compile(r"\b(everyone|everybody|all of you|both of you|you all|you two|you three|guys|"
                         r"disciples)\b", re.I)

STOP = set("""a an the and or but so to of in on at for with from by as is are was were be been am i you he she it
we they me him her them my your his its our their this that these those do does did not no yes just very too
what why how who where when there here then than now up down out over into off again more some any all can will
would should could""".split())


def aliases(character, role=""):
    out = {character.short_name.lower(), character.name.lower()}
    r = (role or "").lower().strip()
    if r:
        out.add(r)
        out.update(ROLE_WORDS.get(r, []))
    return out


def addressed(player_text, characters, story):
    """Character ids the player names or addresses in their message (by short name, full name or role word)."""
    low = player_text.lower()
    hits = []
    for cid, c in characters.items():
        for a in aliases(c, story.player_roles.get(cid, "")):
            if re.search(rf"\b{re.escape(a)}\b", low):
                hits.append(cid)
                break
    return hits, bool(GROUP_WORDS.search(low))


def choose_speakers(present_ids, characters, story, player_text, recent_speakers, rng, max_speakers=2, focus=()):
    """Pick 1-2 characters to speak. Returns (chosen_ids, focus_ids).
    Addressed characters first. If nobody is addressed, the conversation keeps its focus: the characters the
    player was last talking to ("*I sit beside her* You don't have to tell me." still goes to Soha).
    Otherwise those who spoke least recently. recent_speakers: list (oldest first) of lists of short names."""
    if len(present_ids) <= 1:
        return list(present_ids), list(present_ids)
    hit, group = addressed(player_text, {i: characters[i] for i in present_ids}, story)
    if hit or group:
        focus = hit
    else:
        hit = [i for i in focus if i in present_ids]
    return _pick(present_ids, characters, hit, group, recent_speakers, rng, max_speakers), list(hit)


def _pick(present_ids, characters, hit, group, recent_speakers, rng, max_speakers):

    def staleness(cid):
        name = characters[cid].short_name
        for age, names in enumerate(reversed(recent_speakers)):
            if name in names:
                return age          # 0 = spoke in the last reply
        return 99                   # has not spoken recently

    others = sorted([i for i in present_ids if i not in hit], key=lambda i: (-staleness(i), rng.random()))
    if hit:
        chosen = hit[:max_speakers]
        # sometimes a second, unaddressed character interjects (the one who has been quiet longest)
        if len(chosen) < max_speakers and others and (group or rng.random() < 0.3):
            chosen.append(others[0])
        return chosen
    n = max_speakers if (group or rng.random() < 0.35) else 1
    return others[:n]


def _ngrams(words, n):
    return [" ".join(words[i:i + n]) for i in range(len(words) - n + 1)]


def overused_phrases(model_texts, names=(), min_replies=3, window=6, limit=6):
    """Phrases (1-4 words) that appear in at least min_replies of the last `window` replies.
    Pure stop-word n-grams and character names are ignored. Longer phrases win over their parts."""
    recent = model_texts[-window:]
    if len(recent) < min_replies:
        return []
    name_set = {n.lower() for n in names}
    seen_in = Counter()
    for text in recent:
        body = re.sub(r"^[A-Za-z' -]{1,31}:\s*", "", text, flags=re.M)  # drop speaker labels
        words = re.findall(r"[a-z][a-z'-]*", body.lower())
        grams = set()
        for n in (1, 2, 3, 4):
            for g in _ngrams(words, n):
                parts = g.split()
                if all(p in STOP for p in parts) or any(p in name_set for p in parts):
                    continue
                if n == 1 and (len(g) < 5 and g not in {"hoho", "hah", "hmph", "tsk"}):
                    continue
                grams.add(g)
        seen_in.update(grams)
    common = [(g, c) for g, c in seen_in.items() if c >= min_replies]
    common.sort(key=lambda gc: (-len(gc[0].split()), -gc[1]))
    picked = []
    for g, _ in common:
        if any(g in p for p in picked):
            continue
        picked.append(g)
        if len(picked) >= limit:
            break
    return picked


def shape_hint(model_texts):
    """If the last three replies opened the same way, ask for a different opening."""
    if len(model_texts) < 3:
        return ""
    firsts = [t.strip().splitlines()[0] if t.strip() else "" for t in model_texts[-3:]]
    if all(f.startswith("**") for f in firsts):
        return "Open this reply with a spoken line or a very short action, not a scene description."
    if all(f and not f.startswith(("**", "(")) for f in firsts):
        return "Open this reply with a short action or detail in narration."
    return ""


# Kinds of events for the "something happens" stage of a long story reply. The engine picks one that has not been
# used recently, so scenes do not all get the same messenger with a scroll.
EVENT_KINDS = [
    "someone new arrives (a visitor, a servant, a rival, a messenger with a task)",
    "news or a message changes the plan",
    "a small accident or mishap",
    "the weather or the surroundings change in a way that matters",
    "an order or a task interrupts what they were doing",
    "a disagreement between characters turns into a real argument",
    "a sound, a sight or a discovery draws everyone's attention",
    "someone's private worry slips out in a way that fits what they know",
    "a challenge, a bet or a test is proposed",
    "something is lost, broken or found",
]


def choose_event(recent, rng):
    fresh = [e for e in EVENT_KINDS if e not in recent[-4:]]
    return rng.choice(fresh or EVENT_KINDS)
