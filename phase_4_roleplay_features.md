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

## Info panel
Built from saved state, not written by the model each time: date/time, player info, the story's `panel_fields`, and each relationship's mood and label.

## Controls
- New chat opens with the opening scene or greeting
- Regenerate, swipe between versions, continue, edit, branch, stop
- Reply length: short, medium, long
- Create, edit, duplicate and archive characters, players, stories and lore
- Import a character or story from JSON

## Content rules
Enforce them from the `age` fields in code, and add tests that try to get around them through cards, side notes and story setup.

## Done when
I can create a character chat and a multi-character story in the command line and use every control.
