"""Memory retrieval for part 4: SQLite full-text search first, scored by relevance, importance, recency and pins.
Only memories on the active branch that are not replaced, and that at least one character in the scene knows."""
import re


EVERYONE = "everyone"


def knowers(m, present_ids):
    kb = m["known_by"]
    if kb == EVERYONE:
        return list(present_ids)
    return [k for k in kb if k in present_ids]


def retrieve(store, chat_id, query, *, present_ids, visible_message_ids=(), limit=6, token_budget=450,
             count=lambda t: len(t) // 4, context="", names=(), details=None):
    """Returns a list of (memory, knower_ids) for the prompt, best first.
    query: the player's newest message (it drives the search). context: recent story text (half weight).
    names: character and player names, left out of the search (they match almost every memory).
    visible_message_ids: messages still in the prompt history; their memories are skipped unless clearly relevant
    or a changed fact (the model does not reliably read old history).
    details: an optional list; it is filled with {"memory", "who", "score", "relevance"} for every candidate, best
    first (relevance: to the player's message only, 0..1 where 1 is this turn's best match)."""
    live = {m["id"]: m for m in store.memories(chat_id)}
    if not live:
        return []
    ids = set(live)
    main = {m["id"]: m["relevance"] for m in store.search_memories(chat_id, _strip(query, names), limit=80,
                                                                   only_ids=ids)}
    side = {m["id"]: m["relevance"] for m in store.search_memories(chat_id, _strip(context, names), limit=80,
                                                                   only_ids=ids)} if context else {}
    top_main = max(main.values(), default=0) or 1.0
    top_side = max(side.values(), default=0) or 1.0
    newest = max(live)
    visible = set(visible_message_ids)
    scored = []
    for mid, m in live.items():
        rel = max(main.get(mid, 0.0) / top_main, 0.5 * side.get(mid, 0.0) / top_side)
        if m["source_message_id"] in visible and not m["pinned"] and not m["supersedes_id"] and rel < 0.6:
            continue      # already in the prompt history and not clearly about this question
        who = knowers(m, present_ids)
        if not who:
            continue      # nobody in the scene knows it: never show it (the player keeps their own knowledge)
        if rel == 0 and not m["pinned"] and m["importance"] < 5:
            continue      # unrelated and not crucial
        recency = mid / newest
        score = rel * (0.6 + 0.1 * m["importance"]) + 0.05 * m["importance"] + 0.1 * recency + \
            (1.0 if m["pinned"] else 0.0)
        scored.append((score, m, who))
        if details is not None:
            details.append({"memory": m, "who": who, "score": score, "relevance": main.get(mid, 0.0) / top_main})
    scored.sort(key=lambda x: -x[0])
    if details is not None:
        details.sort(key=lambda d: -d["score"])
    out, used = [], 0
    for score, m, who in scored:
        if len(out) >= limit:
            break
        cost = count(_short(m["text"])) + 12
        if used + cost > token_budget:
            continue                       # too big for what is left: try the next one
        out.append((m, who))
        used += cost
    return out


def _strip(text, names):
    """Remove names (and the [Player] label) from search text."""
    t = re.sub(r"^\[[^\]]+\]\s*", "", text or "")
    for n in sorted({x for x in names if x}, key=len, reverse=True):
        t = re.sub(rf"\b{re.escape(n)}(?:'s)?\b", " ", t, flags=re.I)
    return t


def _short(text, limit=300):
    """Memories are shown at most this long (a very long hand-made memory must not crowd out the rest)."""
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def format_memories(picked, chars, present_ids):
    """Part 4 lines. Each memory says who in the scene knows it, so others do not act on it."""
    if not picked:
        return []
    lines = ["Memories (from earlier in the story):"]
    for m, who in picked:
        if m["known_by"] == EVERYONE or set(who) >= set(present_ids):
            lines.append(f"- {_short(m['text'])}")
        else:
            names = ", ".join(chars[w].short_name for w in who if w in chars)
            lines.append(f"- {_short(m['text'])} (known only to {names})")
    return lines
