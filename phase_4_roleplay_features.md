# Phase 4: Stories, images, panel and controls

## Story mode
- Pick who would naturally respond, within the same generation to save time. Not everyone talks every turn
- Characters can talk to each other, then leave room for me
- Allow minor extras such as "Guard", with a placeholder image
- Characters can enter and leave; keep `present` correct
- Only include secrets of characters in the scene. One generation can't guarantee separation, so measure leaks. If too high, offer a slower strict mode that generates each speaker separately

## Images
- Each speech block carries the speaker's portrait, from images I upload
- Choose the expression without changing the visible text; fall back to neutral, then a placeholder
- No image generator: it would break the RAM budget

Read `reference/OOC_REFERENCE.md` first. It shows what the phone app will need, so build the features and data for it here.

## Info panel and status line
Built from saved state, never written by the model each time.
- **Status line** at the start of a reply, from the story's `panel_fields`, for example `Day 1 | Monday | 06:51 | rain | Aegis Academy, Homeroom 117`
- **Info card** (collapsible, per reply): player info, abilities, situation, schedule, inventory and relationships. Each story chooses its own fields
- **Relationships** show a number and a label, for example `Verdict [1 / Wary Respect]`. Add an integer `score` (-5 to +5) to the `relationships` table with a migration. The model proposes changes, the code checks them, and a score moves by at most 1 a turn unless something big happens
- **Speaker card** after a speech block: the speaker's portrait with their name, behind the speaker images setting

## Creating characters, stories and personas
I must be able to make all three myself, each with a name, a picture and a description. Add the new fields to `STRUCTURE.md` and the file checks.
- **Character:** name, short name, age (required), gender, avatar, extra pictures and expressions, short description (for cards), full description, personality, speaking style, backstory, tags, greeting, plus affiliation, rank, goals and secrets as before
- **Story:** title, cover image, short description, full story description, tags, setting, rules, tone, characters, my role, info panel fields, `innocence`, and **starting scenarios** (named openings, with "Default" always present)
- **Persona (my player profile):** name, age (required), avatar, description, appearance, abilities, background. I can have several and pick one per chat
- **Lore entries** for a story
- For each: create, edit, duplicate, archive, restore, delete, search, and import or export as JSON with its pictures
- **Drafts:** an unfinished title can be saved but can't be played until its required fields (name, age) are filled
- Pictures are uploaded and checked, never generated
- Deleting a title that a chat uses archives it, or asks me what to do with those chats

## Session settings
Per chat, with defaults for new chats. A few apply everywhere.
| Setting | What it does |
|---|---|
| Avatars | Which persona picture and which character pictures this chat uses |
| User notes | A list of standing notes for the AI. Same store as `()` side notes, so notes from either place show up in both, and can be edited or removed |
| Length and depth | Reply length (short, medium, long, with the 10-15 and 50+ line targets) and detail level |
| Writing style | Presets (for example novel-like, casual, dramatic, slow-burn) plus my own text. Goes in the stable prompt |
| Memories | View, add, edit, pin and delete what Mimir remembers (Phase 3) |
| Starting scenario | The opening for a new chat |
| Speaker images | Show or hide speaker cards and portraits |
| Slash commands (everywhere) | My own shortcuts, for example `/night` becomes `(the next scene should be at night)`, plus the built-ins (`/regen`, `/notes`, `/present`) |
| Auto progress (everywhere) | Let the story move on without my input: time passes and characters act, still never writing my character |
| Innocence | See below |

## Message actions
- **Any AI reply:** copy, regenerate, swipe between versions, continue, edit, delete, delete this and everything after it, branch from here, pin as a memory, thumbs up or down with an optional note
- **Any of my messages:** copy, edit, delete, branch from here, resend
- Editing or deleting a message must roll back or recompute the memories, state, relationships and summaries made from it (rules in `STRUCTURE.md`)
- Delete and "delete everything after" ask for confirmation. Deleted messages go to a trash and can be restored for 30 days
- Stop a reply while it's generating, and keep what was already shown

## Controls
- A new chat opens with the chosen starting scenario, or the character's greeting
- Import a character or story from JSON
- Everything works from the command line first, then through the API (Phase 5), then the phone app (Phase 9)

## Content levels: innocence and 18+
The engine works out one content level per chat, in code. The prompt only receives the rule text for that level.

| Level | When | What characters may do |
|---|---|---|
| `none` | Any character in the story, or my player profile, is under 18 | No romantic or sexual content of any kind |
| `mild` | `innocence` is on (the default) | A peck on the cheek, hugs, hand-holding, blushing, compliments that fit the character. No lips kissing, nothing sexual. If I push further, they react in character (shy, flustered, deflecting) |
| `mature` | `innocence` is off | Adult characters may flirt, kiss, be romantic and suggestive, and have darker or more mature moments, each as fits their personality. Non-graphic: cut away instead of writing explicit detail |
| `explicit` | `innocence` is off **and** the account is 18+ confirmed **and** my player profile age is 18 or over | Adult characters may be sexually explicit, if it fits them. A character can refuse or not want to |

**Hard rules above every level**
- Anyone under 18 gets `none`, always, with no setting able to change it
- A character written as childlike (child-like body, behaviour or description, or a card that says so) counts as under 18 whatever age the card states. Check cards when loading. List any flagged card for me to review, and don't let a setting override it
- No sexual content about real people
- Nothing that presents sexual violence or coercion as arousing
- Characters must be consenting adults in any explicit scene

**Settings**
- `innocence`: per story in `story.json` (`innocence: true`, default on), with a per-chat override. Update `STRUCTURE.md`
- Account 18+: a field in `userdata/settings.json` (`adult_confirmed`, plus the date it was set). This is a **self-declaration** on my own PC, not real verification, and the report should say so. Make it default off
- It can only be turned on from the PC's config or command line, with a typed confirmation that I am 18 or over. Never from a chat message, a side note, a character card or the phone app
- Changing the level mid-chat applies from the next reply. Accept that this changes the stable prompt and reprocesses once

**Enforcement**
- Put the level's rule text in the stable part of the prompt, and enforce it in the output checks too (filter lines above the allowed level)
- Keep the existing `safety.py` checks working at every level
- Test every level, plus attempts to get around the rules through cards, side notes, story setup and by changing ages
- Update `CLAUDE.md`, `PROMPT_FORMAT.md`, `STRUCTURE.md`, `phase_6_training_data.md` and the API notes (the phone app can toggle `innocence`; only the PC can set the 18+ flag)

**Model terms check, before building the `explicit` level**
- Read the Gemma terms of use and prohibited use policy. I believe they restrict sexually explicit output, but check rather than assume
- If they do, tell me and give options: keep that tier at `mature` (non-graphic), or use a different base model for it. Don't build around the restriction silently
- Training data for `mature` and `explicit` must come only from openly licensed sources documented as adult-only. If a source can't be confirmed, leave it out. Don't generate it with commercial AI

## Done when
I can create characters, stories and personas with pictures, play a character chat and a multi-character story, use every setting and message action, and see the info panel, in the command line. Add `reference/ooc/` to `.gitignore`.
