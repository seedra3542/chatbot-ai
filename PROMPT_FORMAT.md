# Mimir prompt format

This is the contract between the engine (`server/engine/prompt.py`) and the training data (Phase 6). Training examples
**must** be rendered by the same builder, so the fine-tuned model sees exactly what it will see live.

Model: Gemma 4 E4B-it (Q5_K_M main, Q4_K_M fallback). The engine renders the prompt text itself and calls
llama-server's `/completion` with `id_slot: 0` and `cache_prompt: true`. It does not use `/v1/chat/completions`,
because Gemma's Jinja template costs about 1.4 s per turn at 16k (Phase 1, finding 3).

## 1. Turn format (Gemma 4, thinking off)

```
<bos><|turn>system
{part 1}

{part 2}<turn|>
<|turn>user
{history user turn}<turn|>
<|turn>model
{history reply}<turn|>
...
<|turn>user
{part 4}

{part 5}<turn|>
<|turn>model
```
- `<bos>` is added by llama-server. Generation ends at `<turn|>` (the model's end-of-turn token)
- There is no `<|think|>` token, so thinking is off. The server also runs with `--reasoning off`
- This matches llama.cpp's `/apply-template` output for the same messages (checked in Phase 2)
- Text from users and cards goes through `safety.neutralise()`, so `<|turn>`, `<turn|>` and similar strings can never form control tokens

## 2. Layout and budgets

Order matters for prompt-cache reuse: anything that changes often goes late.

| Part | Where | Contents | Changes | Budget at 8k (tokens) |
|---|---|---|---|---|
| 1 | system turn | Rules, content rules, story (title, setting, tone, rules), one-line cast, player profile | Never during a chat | rules 600 + profile 300 |
| 2 | system turn, after part 1 | Full cards of characters in the scene, always-on lore, summary of older events | When the cast present changes or the summary is rebuilt | story and cards 1800, summary 700 |
| 3 | user/model turns | Recent messages, append only, never reformatted | Grows every turn, trimmed in large blocks | 3000 |
| 4 | final user turn, before the message | `[Now]` block: who is present, who speaks this reply, retrieved lore (with `known only to:` tags), active side notes (new ones marked), overused phrases to avoid, opening hint, emotion cue, cut-off cue, out-of-character questions | Every turn | 800 |
| 5 | final user turn | `[Player]` and the player's message | Every turn | (inside part 4's 800) |
| reply | model turn | Mimir's reply | | 600 |

Measured on the fixtures (Phase 2): part 1 is 760-820 tokens, part 2 is 190 (1 character) to 530 (3 characters and lore), part 4 is under 50. After about 15 turns the whole prompt is 2,100-2,600 tokens.
Part 1 fits its 600 + 300 target with room to spare; the speech-cue and emotion rules account for most of it.

- No timestamps, random IDs or unordered collections in parts 1-3. Cast order follows `story.character_ids`; card order follows the present list
- **Trimming:** when part 3 is over budget, whole user/model pairs are dropped from the oldest end until it is at 60% of budget (`history_trim_to`). This happens in one go, so the cache prefix then stays stable for many turns. Phase 3 will summarise dropped messages into part 2
- **Part 4 in history:** see section 6. The decision is to **drop** part 4 from past turns

## 3. Part 1: rules text

The exact text is `RULES` in `server/engine/prompt.py`, with the player's name and pronouns filled in. Summary:
- `*text*` is the player's action, `"text"` is the player's speech, and side notes are listed under "Side notes"
- Reply lines: `**narration**` (third person, present tense), `ShortName: "speech"`, and `(out-of-character)` only when truly needed
- Never write the player's words, actions, thoughts, feelings or decisions. End where the player would respond
- Keep characters' voices and knowledge separate. Characters may disagree, refuse, lie or dislike the player
- Vary openings and reply shapes, and do not repeat lines
- Speech cues and emotion rules (section 5)
- Only characters who would naturally react speak; often one or two is enough
- Content: no sexual content about real people. If anyone in the story is under 18, a hard rule follows: no romantic or sexual content of any kind

## 4. How the player's message is shown (part 5)

The engine parses the raw message (`server/engine/parser.py`) and shows only the story parts:
```
[Hyun]
*I lower the sword*
"I'm done for today."
```
- Each direction is one line in single asterisks, in the player's own words and person
- Each speech segment is one line in double quotes
- Side notes are removed from the message and listed in part 4 (`Side notes (from the user, not part of the story; follow them):`). One-time notes are marked `(for this reply only)`
- History stores this same text, so old player turns are never reformatted

**Parser decisions**
- Brackets inside a closed direction are part of the direction: `*I smile (barely)*`
- An unclosed `*` or `**` opens a direction that runs to the end of that line, or up to a side note on that line (so characters never hear the note)
- A `*` followed by a space is literal (`5 * 3`). `\*`, `\(`, `\)` and `\\` are literals
- Nested brackets stay inside one side note: `(keep him strict (very strict))`
- Emoticon brackets with symbol eyes never open or close a side note: `:) :( ;) :-) =) (:`. Letters and digits are not treated as eyes, so `(she is 8)` and `(press x)` are normal side notes
- A lone bracket is text
- One-time side notes contain phrases such as "this time", "this once", "for this reply" or "in your next response". Wording like "from now on", "always" or "not just this time" makes a note permanent
- A side note ending in `?` is a question to Mimir: it is answered in a `()` line and not stored. Polite requests ("could you keep him strict?", "please ..., ok?") are notes, not questions
- Commands are handled by the engine without the model: `(clear notes)`, `(clear my notes)`, `(reset notes)`, `(no more side notes)`, `(remove note 2)`, `(remove notes 1 and 3)`, `(remove the second note)`, `(remove the last note)`, and `(remove the note)` when there is exactly one
- Messages over 6,000 characters (or 1,500 tokens after parsing) are refused with a clear message

**Side-note-only messages.** The engine handles these itself:
1. It stores the note.
2. It asks the model for exactly one `(...)` line, with a grammar that allows only that.
3. It does not add the exchange to the story history, so the story never moves on.

## 5. Speech cues and emotion (training data must follow these too)

**Stutters:** `a-ah`, `u-uhmm`, `I-I` mean the speaker is stuttering: nervous, shy, scared, flustered, cold or hurt. Judge which from the scene. Ordinary hyphenated words are not stutters. Characters use stutters themselves when it fits. The parser and output checks pass them through unchanged.

**Cut-offs:** `--` at the end of speech (`hello--`) means the speaker was cut off, by themselves or by someone else. `—` (em dash) and `–` (en dash) count the same, because phone keyboards swap them in.
- If the player is cut off, part 4 adds: `{Player}'s last line was cut off. Something or someone may have interrupted him, or he trailed off. Do not finish his sentence.` (pronouns follow the player's gender field: male/female/he/she forms, otherwise they)
- A character can interrupt another: the first line ends with `--`, and the next line shows who or what cut in
- Never finish the player's cut-off sentence

**Emotion**
- Each character has a current mood that follows from events, carries over between turns and changes believably. In Phase 2 the mood lives in the conversation itself; Phase 3 will add tracked moods to part 4
- Show it through word choice, pauses, stutters, cut-offs and `**` actions, not only by naming the feeling
- Characters react differently to the same event, according to personality and relationship
- Notice the emotion in the player's words and actions, and respond to it
- Don't overdo it: use these only when they fit the character and the moment

## 5b. Variety and emotion steering (config `[quality]`, all on by default)
Lines the engine may add to part 4:
```
Speaking in this reply: Soha. Jinyun, Gwak may act in narration or stay silent, but do not speak.
- make it start raining (NEW: make it clearly visible in this reply)
Overused lately, do not use in this reply: "hohoho", "little one".
Open this reply with a spoken line or a very short action, not a scene description.
The character Hyun is talking to reacts to the feeling behind Hyun's words and actions, in their own voice. Never describe Hyun's feelings yourself: show only the characters' responses. Harsh characters stay harsh but are never cruel to someone genuinely hurting; let any hidden warmth from their card show in one small word or action.
```
After the player's message, when notes are active: `[Reminder: follow the side notes: ...]`. This text is part of the prompt only and is not stored in history.

- **Who speaks.** In story mode the engine picks 1-2 speakers. Addressed characters come first (by short name, full name or role word: teacher means "master", elder means "elder"). If nobody is addressed, the conversation focus from the last turn carries over. Otherwise the characters who spoke least recently are picked. A second speaker is added sometimes (30%, or always for "everyone"). The grammar and the line checks only allow the chosen names, with at most 2 distinct speakers per reply
- With `emotion_hint` on, the Emotion rules in part 1 are replaced by the stronger version (`EMOTION_RULES` in `prompt.py`), and `VARIETY_RULE` is added
- Training data (Phase 6) must use the same part 4 lines, so the model learns to follow them

## 6. Part 4 in history: drop or keep (Phase 2 experiment)

See `reports/phase_2.md`, section "Part 4 experiment". Decision: **drop**. The engine stores part 4 with each user turn (`Turn.state`) so a regenerate reuses it, but past user turns in the prompt contain only part 5.

## 7. Output format and checks

Every reply line is one of:
```
**Rain hits the courtyard as he turns.**
Jinyun: "Again. From the first stance."
(I lost track of whether Soha is still injured. Is she?)
```
- A llama.cpp GBNF grammar (`output.build_grammar`) allows only these line shapes. Speaker names are limited to the characters present, so the player's name can never be a speaker. At most 8 lines per reply
- Each line is checked before it is shown (`output.LineValidator`): format, allowed speaker, never the player, no bolded speech, no narration that writes the player (heuristic, section 8), at most one `()` line, no word-for-word repeat of a recent line, and the content filter when a minor is present
- A failing line is never shown. Generation is cancelled and resumed from the accepted lines with a new seed, up to 3 times. After that the reply ends at the last good line, or a clear error is shown if there are none. An empty reply, a reply cut by the token limit, or a dropped stream counts as a failure. Abandoned attempts count against the 600-token reply budget
- Regenerate replaces the last reply. It uses the current side notes, plus the one-time notes and cues of the original message. If it fails, the previous reply is kept
- Output: plain text (as above) and blocks `{type: direction|speech|note, name, character_id, text}`

## 8. Lore visibility
`known_by: "everyone"` is public. A list of ids (or one id) is shown as `(known only to: Jinyun, Hyun)`. An empty list, or ids not in this story, shows `(known to no character here)`. It is never treated as public by mistake.

## 9. Known limits
- The check for writing the player is a keyword and clause heuristic. It catches the common cases ("You nod", "Hyun steps back", "your heart pounds"), but not every possible phrasing. Its measured false-positive and false-negative rates are in the Phase 2 report
- Narration lines must end like a finished sentence (`.`, `!`, `?`, `…`, a closing quote or bracket, or a dash), otherwise they are regenerated
- Sampler: temperature 0.8, top_p 0.95, min_p 0.05, DRY (0.8 / 1.75 / 2 / last 8192 tokens). XTC was tested and rejected
