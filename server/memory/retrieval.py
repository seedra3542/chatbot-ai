"""Memory retrieval for part 4: SQLite full-text search first, scored by relevance, importance, recency and pins.
Only memories on the active branch that are not replaced, and that at least one character in the scene knows."""

EVERYONE = "everyone"


def knowers(m, present_ids):
    kb = m["known_by"]
    if kb == EVERYONE:
        return list(present_ids)
    return [k for k in kb if k in present_ids]


def retrieve(store, chat_id, query, *, present_ids, visible_message_ids=(), limit=6, token_budget=450,
             count=lambda t: len(t) // 4):
    """Returns a list of (memory, knower_ids) for the prompt, best first.
    visible_message_ids: messages still in the prompt history (their memories are skipped: already in context)."""
    live = {m["id"]: m for m in store.memories(chat_id)}
    if not live:
        return []
    hits = {m["id"]: m["relevance"] for m in store.search_memories(chat_id, query, limit=80, only_ids=set(live))}
    top_rel = max(hits.values(), default=1.0) or 1.0
    newest = max(live)
    visible = set(visible_message_ids)
    scored = []
    for mid, m in live.items():
        if m["source_message_id"] in visible and not m["pinned"] and not m["supersedes_id"]:
            continue      # already in the prompt history (but a CHANGED fact is always eligible: models miss changes)
        who = knowers(m, present_ids)
        if not who:
            continue      # nobody in the scene knows it: never show it (the player keeps their own knowledge)
        rel = hits.get(mid, 0.0) / top_rel
        if rel == 0 and not m["pinned"] and m["importance"] < 5:
            continue      # unrelated and not crucial
        recency = mid / newest
        score = 1.0 * rel + 0.12 * m["importance"] + 0.25 * recency + (1.0 if m["pinned"] else 0.0)
        scored.append((score, m, who))
    scored.sort(key=lambda x: -x[0])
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
