# OOC reference screens

18 screenshots of the OOC roleplay app, in `reference/ooc/`. They are for **layout and feature ideas only**.

## Rules for using them
- Do not copy OOC's name, logo, artwork, text or code. Mimir gets its own look
- Do not scrape, automate or train on OOC. These screenshots are my own phone's screens
- The cover art in them belongs to other people. Keep `reference/ooc/` out of git (add it to `.gitignore`)
- Where a screenshot shows something unclear, ask me instead of guessing

## The screens
| # | File | What it shows | For Mimir |
|---|---|---|---|
| 01 | `01_session_settings.png` | Session Settings. Defaults for new sessions: Avatars, User Notes, Length & Depth, Receive Messages (a toggle). Global: My Slash Commands, View Scene Image, View Character Scene Image, Pull to Auto Progress, Switch to Clean Font in Story Chat | Keep all except Receive Messages (purpose unclear, skip until I say) |
| 02 | `02_chat_side_drawer.png` | Menu inside a chat: story name with an edit pencil, then Play Guide, Avatars, User Notes, Length & Depth, Writing Style, Memories, a scene image toggle, and Starting Scenarios (Default) | Keep. Drop the credit counter. Play Guide becomes a short help page |
| 03 | `03_chat_story_reply.png` | Chat: back button, title, a model selector, menu button. A line saying the session is AI fiction. Narration in a dimmer colour, spoken words brighter. Input bar "What do you do?" with three round buttons (asterisk, slash, a list with a sparkle) and send | Same dim and bright idea, but Mimir's format is `Name: "text"` with a portrait. The sparkle button probably suggests ideas or replies (unconfirmed) |
| 04 | `04_story_info.png` | Story page: cover, title, author, tags, short description, counts, long story description, Continue Session and New Session | Keep. Drop the counts, likes and comments |
| 05 | `05_character_info.png` | Character page: name, author, tags (number of images, genre, gender, character), description, View All, Continue Session and New Session | Keep |
| 06 | `06_history.png` | History: Story and Character tabs, edit and settings icons, chats with cover, title, last message or status line, and time | Keep |
| 07 | `07_search.png` | Search bar, recent searches (removable, Delete All) and popular searches | Keep search and recent searches. Drop popular |
| 08 | `08_my_page.png` | Profile page: name, followers, credits and Recharge. Service: Session Settings, Personalization, Favorites, Subscriptions, Manage Blocked Content. Benefits: Activity Badge | Keep Session Settings, Personalization (personas and avatars) and Favorites. Drop the rest |
| 09 | `09_my_titles.png` | My Titles: All / Story / Character / Unregistered filters, sort, list with Public and type tags, stats, a menu per title and a + button | Keep, with Drafts in place of Unregistered (my guess at its meaning). No Public |
| 10 | `10_notifications.png` | Notifications with tabs (All, News, Like, Comment, Follow) | Drop |
| 11 | `11_credits.png` | Buying credits, Auto-Reload, Free Credits | Drop. Mimir has no credits or payments |
| 12 | `12_home_story_ranked.png` | Home, Story tab: category chips (Main, Rankings, Today, Fantasy, Romance...), Top Ranked cards, promo banner, Popular Originals | Keep the tabs, tag chips and card rows. Replace rankings with recently played and my titles |
| 13 | `13_home_story_featured.png` | Home with a featured carousel, a dismissible banner, and Recently Played Stories | Keep Recently Played. Skip featured and promos |
| 14 | `14_home_character.png` | Home, Character tab: featured character, Recently Played Character, Tags | Keep |
| 15 | `15_splash.png` | Splash screen with the logo | Own logo |
| 16 | `16_chat_info_panel_relationships.png` | Lower part of an info card (inventory, relationships written like `Name[1/Wary Respect]`). Under a reply: an action row (image, a branch or regenerate icon, a more menu). My message has its own row (branch, more menu). A status line (day, weekday, time, weather, place). Scroll up and down buttons | Keep. See Phase 4 |
| 17 | `17_chat_info_panel_start.png` | Top of an info card: date and time, a line with name, gender, age and a picture, then Ability, Martial Arts, Situation, Schedule and Relationships with a mood emoji and a role for each person | Keep. Fields come from each story |
| 18 | `18_chat_reply_with_character_card.png` | A short reply, its action row, then a banner card of the speaking character (portrait, name, affiliation, rank) | Keep as the speaker card, using uploaded portraits only |

## What matters for Mimir
- Each story has its own info card layout, so panel fields must come from the story (Phase 4)
- Relationships have a number and a label, so the `relationships` table needs a `score` (Phase 4)
- Every message has an action row and a menu, and my own messages too (Phase 4)
- Stories have starting scenarios, user notes, writing style and length and depth settings (Phase 4)
- Chats are called sessions, with history, favorites, search and my own titles (Phases 5 and 9)
- The model selector ("Basic", "Superb") is not needed. Mimir has one model, so leave it out until Phase 8 says otherwise
