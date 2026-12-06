"""Rolling summary of older events (part 2). Prepared in the background before history is full."""
from ..engine.safety import neutralise

SYSTEM = """You write the running summary of an interactive story so it can continue after older messages are
removed. Plain past tense, names instead of pronouns, at most 220 words.
Keep only what will still matter later: promises, secrets and who knows them, names, injuries, possessions, debts,
passwords, places, decisions, changes in how characters feel about each other. Keep these from the old summary too,
unless the newer events changed them (then keep only the new version).
Drop chores, training drills, weather, small talk and repeated actions. Do not invent anything. Never describe the
story as a story or mention a user. Output only the summary."""


def summarise(previous, messages, chars, player):
    lines = []
    for m in messages:
        if m["role"] == "user":
            lines.append(m["prompt_text"].replace(f"[{player.name}]\n", f"{player.name}: "))
        else:
            lines.append("\n".join(l for l in m["raw_text"].splitlines() if not l.startswith("(")))
    body = (f"Summary so far:\n{previous or '(none yet)'}\n\nNewer events to add:\n" + "\n".join(lines) +
            "\n\nWrite the updated summary.")
    return f"<|turn>system\n{SYSTEM}<turn|>\n<|turn>user\n{neutralise(body)}<turn|>\n<|turn>model\n"
