# Phase 9: Phone app

Read `CLAUDE.md`, `STRUCTURE.md`, `API.md` and `reference/OOC_REFERENCE.md` first. Build from the API only.

## Goal
An app on my phone to play Mimir on my PC from anywhere, with the layout ideas from the OOC screenshots and its own look.

## Rules
- Layout and features only. No OOC logo, name, artwork, text or code
- Dark theme, simple and fast, big touch targets, usable one-handed
- The phone keeps only a cache and my login token (in secure storage)
- No store, credits, subscriptions, public sharing, likes, comments, followers, rankings or notifications

## Tech choice
Pick the lightest option and say why. Default to a **web app (PWA) served by the Mimir server**, added to my home screen, so there is nothing to sign or publish. A native **.NET MAUI** app is possible (I have used it before) if you can show a real benefit. Ask me before building anything heavy.

## Screens
| Screen | Based on | Contents |
|---|---|---|
| Connect | 15 | Logo, connection status to my PC (loading, ready, busy, offline), server address and token on first run |
| Home | 12-14 | Story and Character tabs, tag chips, recently played, my titles, search icon |
| Search | 07 | Search my titles, recent searches, tags |
| Title page | 04, 05 | Cover or avatar, name, tags, description, Continue session and New session with a starting scenario picker |
| History | 06 | Chats with cover, title, last message preview and time, Story and Character tabs |
| My titles | 09 | All, Story, Character and Drafts filters, a menu per title, a + button to create |
| Create and edit | new | Forms for character, story, persona and lore: name, picture from camera or gallery, description, tags, the other fields, save as draft |
| Chat | 03, 16-18 | See below |
| Chat menu | 02 | Story name and edit, Avatars, User notes, Length and depth, Writing style, Memories, Speaker images, Starting scenarios |
| Settings | 01, 08 | Defaults for new chats, slash commands, personas, favorites, server connection, `innocence` toggle (not the 18+ flag), theme and font |

## Chat screen
- Directions dimmer, speech brighter with the speaker's name and portrait. Replies stream in line by line
- Status line and a collapsible info card on each reply
- Message actions through a button row and a menu (the Phase 4 list), and swipe between versions
- Input bar with buttons to insert `**` actions, insert `(` side notes, open slash commands, send and stop. Add a suggest-reply button only if it is cheap to build
- Scroll to top and bottom buttons, auto progress, and a line at the start saying the session is fiction
- Keep my draft if the connection drops. Show clearly when my PC is offline or asleep, and fetch the finished reply when it is back

## Keys and providers
- The app talks only to the Mimir server. It never calls a model provider directly and never holds a provider key or the 18+ flag

## Tests
- On my real phone over Tailscale, on mobile data and on Wi-Fi
- Create a character, story and persona with pictures, play both modes, use every message action, and cut the connection mid-reply
- Report load time, first-line time on the phone, and battery and data use for an hour of play
- Font size, contrast and screen reader labels

## Done when
I can do everything in the reference screenshots that Mimir supports, from my phone, away from home.
