# Phase 2: Core engine

Use the untrained base model.

## 1. Prompt layout (write `PROMPT_FORMAT.md`)
One prompt builder, used by the live engine **and** later by training data.

Order matters for speed. Anything that changes often goes late.

1. **Stable:** rules, story setting, one-line cast list, player profile
2. **Changes rarely:** full cards of characters in the scene, always-on lore, summary of older events
3. **Append only:** recent messages, never reformatted
4. **Changes each turn, next to my newest message:** scene state, who is present, relationships, retrieved memories and lore, active side notes
5. My newest message

- No timestamps, random IDs or unordered lists in parts 1-3
- Test whether part 4 is better removed from history next turn or kept. Decide from `cache_n`, speed and quality
- When history is full, trim a large block at once, not one message each turn
- Starting budget for 8k: rules 600, story and cards 1800, profile 300, summary 700, history 3000, part 4 800, reply 600. Tune it, and count real tokens

## 2. Input parser
Follow the input rules in `CLAUDE.md`. Test unclosed `*`, nested brackets, brackets inside directions, emoticons and mixed messages.

## 3. Output control
- Use llama.cpp grammar and/or validation to enforce the format
- My character's name can never be a speaker
- Stream **line by line**: check a line before releasing it, so a bad line is never shown
- If a line breaks the rules, retry a limited number of times, then show a clear error
- A grammar can't catch narration that decides what my character does. Test for it separately
- Output both plain text and blocks (`type`, `character_id`, `name`, `text`)

## 4. Command-line chat
Load a character and profile from JSON and play.

## 5. Speech cues and emotion
Record these in `PROMPT_FORMAT.md` so training data (Phase 6) follows them too.

**Stutters**
- `a-ah`, `u-uhmm`, `I-I` mean the speaker is stuttering: nervous, shy, scared, flustered, cold or hurt. Judge which from the scene
- Ordinary hyphenated words are not stutters
- Characters use stutters themselves when it fits

**Cut-offs**
- `--` at the end of speech (`hello--`) means the speaker was cut off, by themselves or someone else. Treat `—` the same, as phone keyboards may swap it in
- If I am cut off, a character or event may have interrupted, or I trailed off. Use the context
- A character can interrupt another: end the first line with `--`, then show who or what cut in
- Never finish my cut-off sentence for me

**Emotion**
- Each character has a current mood that follows from events, carries over between turns and changes believably
- Show it through word choice, pauses, stutters, cut-offs and `**` actions, not only by naming the feeling
- Characters react differently to the same event, according to personality and relationship
- Notice the emotion in my words and actions, and respond to it
- Don't overdo it: use these only when they fit the character and moment

## Done when
A character chat works, parser and format tests pass, and cache reuse is confirmed in the logs.

Also test that stutters and cut-offs pass the parser and format checks unchanged, and show me sample scenes with different emotions.
