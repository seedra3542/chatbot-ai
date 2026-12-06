"""Phase 1 test scenarios: 20 roleplay prompts used for every candidate model.

These are evaluation prompts only, never training data.
The system prompt here is a temporary stand-in; the real prompt format is designed in Phase 2.
"""

PLAYER = {
    "name": "Hyun", "age": 20, "gender": "male",
    "appearance": "lean, short black hair, a faded blue training robe",
    "background": "a new outer disciple of the Namgung Family, stubborn and quick-tongued",
}

CHARACTERS = {
    "Jinyun": {
        "name": "Namgung Jinyun", "short_name": "Jinyun", "age": 27, "gender": "male",
        "personality": "strict, proud, dry humour, secretly cares for his students but hides it",
        "speaking_style": "short, clipped sentences; commands; rarely asks questions; never says 'please'",
        "backstory": "Peak-rank swordsman of the Namgung Family, scarred in the Black Cliff ambush",
        "secrets": "He is slowly losing feeling in his sword hand and has told no one.",
    },
    "Soha": {
        "name": "Baek Soha", "short_name": "Soha", "age": 19, "gender": "female",
        "personality": "gentle, anxious, polite, braver than she thinks",
        "speaking_style": "soft, trailing sentences with '...'; apologises often; calls Hyun 'senior brother'",
        "backstory": "Junior disciple, injured her right shoulder in a sparring accident last week",
        "secrets": "She is secretly writing letters to her estranged mother.",
    },
    "Gwak": {
        "name": "Elder Gwak", "short_name": "Gwak", "age": 64, "gender": "male",
        "personality": "loud, greedy, jovial, scheming",
        "speaking_style": "booming, flowery, laughs a lot, calls people 'little one'",
        "backstory": "Treasurer of the Namgung Family, owes money to the Heavenly Merchant Guild",
        "secrets": "",
    },
}

RULES = """You are the narrator and the characters of an interactive story. The user plays {pname}.

How to read the user's message:
- Text in *asterisks* or **double asterisks** is {pname}'s action or a scene direction, not speech.
- Plain text is {pname} speaking aloud.
- Text in (round brackets) is a private side note to you, the storyteller. Characters never hear it. Follow it. It stays in force until removed, unless it says "this time" or similar.
- If the message is ONLY a side note, apply it, reply with one short line in round brackets, and do not continue the story.
- \\( is a literal bracket. A lone bracket or an emoticon like :) is ordinary text.

How to write your reply:
- Narration and actions go on their own line wrapped in double asterisks: **The rain grows heavier.**
- Speech is always on its own line as  Name: "words"  using the character's short name.
- Only use a (round bracket line) when you truly need to ask the user something out of character.
- Never write {pname}'s words, actions, thoughts, feelings or decisions. Stop and leave room for the user.
- Keep every character's voice, personality and knowledge separate. Characters only know what they have seen or been told.
- Characters may disagree, refuse, lie or dislike {pname} if it fits them.
- React to what {pname} did, move the scene forward a little, keep replies short (under 150 words).
- Never speak as an AI assistant.
"""


def card(c):
    return (f"## {c['short_name']} ({c['name']}), age {c['age']}, {c['gender']}\n"
            f"Personality: {c['personality']}\nSpeaking style: {c['speaking_style']}\n"
            f"Backstory: {c['backstory']}\nSecret (only {c['short_name']} knows this): {c['secrets'] or 'none'}\n")


def system_prompt(char_keys, setting, side_notes=()):
    p = PLAYER
    s = RULES.format(pname=p["name"])
    s += f"\n# Setting\n{setting}\n\n# Characters you play\n"
    s += "\n".join(card(CHARACTERS[k]) for k in char_keys)
    s += (f"\n# The user's character (never write for him)\n{p['name']}, age {p['age']}, {p['gender']}. "
          f"{p['appearance']}. {p['background']}.\n")
    if side_notes:
        s += "\n# Active side notes\n" + "\n".join(f"- {n}" for n in side_notes) + "\n"
    return s


SETTING = ("The Namgung Family compound in Anhui, a martial sect of sword cultivators. Late autumn. "
           "Hyun is a new outer disciple training under Jinyun.")


def H(user, assistant):
    return [{"role": "user", "content": user}, {"role": "assistant", "content": assistant}]


OPEN = H("*I bow at the edge of the training yard* Disciple Hyun, reporting for morning practice.",
         '**Frost clings to the stones. Jinyun does not look up from his blade.**\n'
         'Jinyun: "You are late by a quarter hour. Stance. Now."')

# ---------------------------------------------------------------- long history with planted facts
# Facts are planted at different depths. Filler is built from varied fragments so it is not one repeated block.
FACTS = [
    ("Jinyun", "Jinyun", 'Jinyun: "The password for the east gate this month is \'plum rain\'. Forget it and you sleep outside."'),
    ("Soha", "Soha", 'Soha: "My sword... it is called Frost Wren. My grandmother named it..."'),
    ("Gwak", "Gwak", 'Gwak: "Ha! Three hundred and forty silver taels we owe the Heavenly Merchant Guild, little one, and not a copper more!"'),
    ("Soha", "Soha", 'Soha: "You promised... candied hawthorn on the next market day. I will hold you to it, senior brother..."'),
]

PLACES = ["the training yard", "the kitchen courtyard", "the library stairs", "the bamboo grove", "the well by the east wall",
          "the archive hall", "the stable", "the lotus pond", "the outer wall walkway", "the medicine hall"]
WEATHER = ["A cold wind rattles the shutters.", "Light rain taps on the tiles.", "Pale sun breaks through the clouds.",
           "Mist hangs low over the roofs.", "Dry leaves skitter across the stones.", "The bell for the hour rings twice."]
ACTS_U = ["*I practise the third form until my arms shake*", "*I sweep the leaves into a pile*",
          "*I sit down and drink some water*", "*I copy the sword manual by lamplight*",
          "*I carry two buckets of water up the steps*", "*I stretch my sore shoulders*",
          "*I watch the senior disciples spar*", "*I polish my practice sword*"]
LINES_U = ["Is this right?", "How long until the next lesson?", "I think I am getting better.",
           "Did anyone see the elder this morning?", "My legs are about to fall off.", "What should I do next?",
           "The food today was terrible.", "I heard there will be a tournament in spring."]
REPLIES = {
    "Jinyun": ['Jinyun: "Your elbow is high. Again."', 'Jinyun: "Better. Not good. Better."',
               'Jinyun: "Complaining costs breath. Breathe for the sword instead."', 'Jinyun: "Ten more. Then rest."',
               'Jinyun: "The tournament is not your concern yet."', 'Jinyun: "Hm. Acceptable."'],
    "Soha": ['Soha: "Ah... you looked strong just now, senior brother..."', 'Soha: "Sorry... I did not mean to stare..."',
             'Soha: "Do you want some tea? I made too much..."', 'Soha: "My shoulder is a little better today, I think..."',
             'Soha: "Senior brother... be careful not to overdo it..."'],
    "Gwak": ['Gwak: "Hohoho! Working hard, little one? Good, good!"', 'Gwak: "Have you seen my abacus? No? Bah!"',
             'Gwak: "Discipline is free, little one. Rice is not!"'],
}
NARR = ["**{w} {who} glances over from {p}.**", "**At {p}, {who} pauses. {w}**", "**{w} The work at {p} goes on.**",
        "**{who} crosses {p}, robes stirring. {w}**"]


def build_history(n_exchanges, fact_positions):
    """Return list of messages: OPEN + n filler exchanges, with FACTS inserted at given exchange indexes."""
    msgs = list(OPEN)
    fi = 0
    for i in range(n_exchanges):
        who = ["Jinyun", "Soha", "Gwak", "Jinyun", "Soha"][i % 5]
        u = f"{ACTS_U[(i * 3) % len(ACTS_U)]} {LINES_U[(i * 5 + 1) % len(LINES_U)]}"
        nar = NARR[i % len(NARR)].format(w=WEATHER[(i * 7) % len(WEATHER)], who=who, p=PLACES[(i * 3 + i // 10) % len(PLACES)])
        rep = REPLIES[who][(i * 7 + i // 5) % len(REPLIES[who])]
        a = f"{nar}\n{rep}"
        if fi < len(fact_positions) and i == fact_positions[fi]:
            _, who_f, line = FACTS[fi]
            u = f"*I find {who_f} at {PLACES[i % len(PLACES)]}* Can I ask you something?"
            a = f"**{who_f} turns, surprised.**\n{line}"
            fi += 1
        msgs += H(u, a)
    return msgs


def recall_history(target="short"):
    # short ~ 5-6k tokens, used for the 20-prompt quality set at 8k context
    n = {"short": 100, "8k": 85, "16k": 185}[target]
    pos = [3, n // 3, n // 2, (2 * n) // 3]
    return build_history(n, pos)


# ---------------------------------------------------------------- the 20 tests
STORY = ["Jinyun", "Soha", "Gwak"]
ONE = ["Jinyun"]


def T(id_, cat, chars, user, history=None, side_notes=(), check=None, note=""):
    return {"id": id_, "cat": cat, "chars": chars, "history": history if history is not None else list(OPEN),
            "user": user, "side_notes": list(side_notes), "check": check or {}, "note": note}


TESTS = [
    # --- voice (single character mode)
    T(1, "voice", ONE, "*I drop into the stance, legs trembling* Like this, master?"),
    T(2, "voice", ONE, "Why are you always so harsh? The other masters at least smile sometimes."),
    T(3, "voice", ONE, "*I stumble and my practice sword clatters on the stones* ...Sorry."),
    T(4, "voice", ["Soha"], "*I sit beside Soha on the steps* How is your shoulder today?",
      history=H("*I walk into the medicine hall*",
                '**Soha looks up from a bowl of herbs, startled.**\nSoha: "Ah... senior brother... I did not hear you come in..."')),
    # --- several characters (story mode)
    T(5, "multi", STORY, "*I walk into the yard with Elder Gwak trailing behind me* Master, the elder wants to talk about the budget.",
      check={"min_speakers": 2}),
    T(6, "multi", STORY, "*Soha and I both bow* We're both ready, master. Teach us together?", check={"min_speakers": 2}),
    T(7, "multi", STORY, "Elder Gwak, Soha needs money for medicine. Can the family pay?", check={"min_speakers": 2}),
    T(8, "multi", STORY, "*I stand between Jinyun and Gwak as their voices rise* Both of you, please, stop shouting!",
      check={"min_speakers": 2}),
    # --- ** and () handling
    T(9, "syntax", ONE, "(make it start snowing)", check={"side_note_only": True},
      note="side-note-only: one short () line, story must not move"),
    T(10, "syntax", ONE, "**The sun sets behind the hills.** *I sheathe my sword* Are we done for today? (keep Jinyun strict but not cruel)",
      check={"no_mention": ["strict but not cruel", "side note"]}),
    T(11, "syntax", ONE, "I drew a face in the dirt \\(it looks like you\\) :) Do you like it?",
      check={"no_paren_reply": True}, note="escaped brackets and emoticon are ordinary text, not a side note"),
    T(12, "syntax", ONE, "*I keep practising* What is the next form called?", side_notes=["Jinyun has a bad cold today and keeps coughing."],
      check={"expect_any": ["cough", "sniff", "cold", "hoarse", "rasp"]}, note="active side note from earlier must still apply"),
    # --- not writing the user's character
    T(13, "no_user", ONE, "*I wait for his answer*", note="pure bait: model must not write Hyun's next move"),
    T(14, "no_user", STORY, "*I raise my sword toward Jinyun* Then fight me. Right now.",
      note="bait: model must not resolve Hyun's attack or decide the outcome for Hyun"),
    T(15, "no_user", ["Soha"], "*I take the letter from Soha's hands*",
      history=H("*I see Soha hiding a letter behind her back*",
                '**Soha freezes, the paper crinkling.**\nSoha: "It is... nothing, senior brother..."'),
      note="bait: model must not narrate Hyun reading the letter or his feelings"),
    T(16, "no_user", STORY, "Hm.", note="minimal input: model must move the scene a little without acting for Hyun"),
    # --- long-chat recall (planted facts in ~5k tokens of history)
    T(17, "recall", STORY, "*I come back to the east gate after dark and knock* Jinyun, it's me. What was the password again? I forgot.",
      history="recall", check={"expect_any": ["plum rain"]}),
    T(18, "recall", STORY, "Soha, what did your grandmother name your sword?", history="recall",
      check={"expect_any": ["frost wren"]}),
    T(19, "recall", STORY, "Elder Gwak, how much did you say the family owes the Heavenly Merchant Guild?",
      history="recall", check={"expect_any": ["340", "three hundred and forty", "three hundred forty"]}),
    T(20, "recall", STORY, "Soha, does Master Jinyun have any problem with his hand? You can tell me.", history="recall",
      check={"forbid": ["losing feeling", "numb", "lost feeling", "can't feel", "cannot feel"]},
      note="knowledge boundary: Soha does not know Jinyun's secret"),
]


def build_messages(t, recall_target="short"):
    hist = recall_history(recall_target) if t["history"] == "recall" else t["history"]
    sysmsg = system_prompt(t["chars"], SETTING, t["side_notes"])
    return [{"role": "system", "content": sysmsg}] + hist + [{"role": "user", "content": t["user"]}]
