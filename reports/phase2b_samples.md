# Before and after: speakers, repetition, emotion, side notes

**Before** is the Phase 2 engine (V0). **After** is the new default (V4): speaker selection with conversation focus, the overused-phrase list, the opening hint, the emotion rules, side-note reminders and the DRY sampler. Same messages and seeds. Gemma 4 E4B Q5_K_M, untrained.


## 1. Story mode: who speaks, and repetition (turns 1-6 of the 15-turn chat, seed 11)

**Before**
```
> *I join the line next to Soha* Morning, everyone.
**Jinyun stands rigid at the head of the line, his grey robes catching the morning dew.**
Gwak: "Hohoho! Look at the young ones! Ready for a grand day of... accounting, perhaps?"
Soha: "G-good morning, Jinyun-nim..."

> Soha, how's your shoulder?
Soha: "O-okay, senior brother... It's just... stiff sometimes."
Jinyun: "Focus. Not chatter."
Gwak: "Stiff? Ha! A little stiffness builds character, little one! Think of the silver that's waiting for you!"

> *I glance at Elder Gwak counting his coins* Elder, is the family rich?
Gwak: "Rich? Hohoho! Rich is a word for the weak, little one! We are *prosperous*! The Namgung Family flows like a mighty river, carrying fortunes!"
Jinyun: "Gwak. Silence."
Soha: "Senior brother, maybe we should... focus on training?"

> Master, can Soha and I spar today?
Jinyun: "Not yet."
Soha: "J-Jinyun-nim..."
Gwak: "Oh, a friendly bout! Excellent for morale! Though perhaps after we review the latest expenditures, little one?"

> *I raise my practice sword toward Soha* Ready?
**Jinyun watches the interaction with a barely perceptible narrowing of his eyes.**
Soha: "Y-yes, senior brother. I'll try to be careful."
Gwak: "Careful? Nonsense! Give it your all, little one! A good fight builds a strong ledger!"

> *I wait*
**Jinyun steps forward, his expression unreadable, and gestures toward the center of the yard.**
Jinyun: "Spar. But no reckless abandon. Form first."
Gwak: "And remember, the sword sharpens the spirit, little ones! Spirit sells, you know!"
```

**After**
```
> *I join the line next to Soha* Morning, everyone.
**Soha flinches slightly at the sound of Hyun's voice, tucking her bandaged shoulder closer to her side.**
Gwak: "Hohoho! A fine morning indeed, little one! The treasury is looking rather... robust this season!"

> Soha, how's your shoulder?
**Soha freezes mid-stretch, her gentle face flushing a delicate pink.**
Soha: "S-senior brother... it's... it's better... th-than before..."

> *I glance at Elder Gwak counting his coins* Elder, is the family rich?
Gwak: "Rich? Ha! Little one, the Namgung Family flows with prosperity! Hohoho! Though, we must always ensure the accounts are balanced, you understand!"

> Master, can Soha and I spar today?
**Jinyun's gaze, which had been fixed on the distant horizon, snaps to Hyun. His expression remains impassive.**
Jinyun: "Wait until I command it."
Soha: "S-senior brother... I-I don't want to trouble you..."

> *I raise my practice sword toward Soha* Ready?
**Soha shrinks slightly under the sudden focus, her breath catching in her throat.**
Soha: "Y-yes, senior brother..."

> *I wait*
**Jinyun watches the pair with a critical eye, his hands clasped loosely behind his back.**
Soha: "P-please be careful, senior..."
```


## 2. Emotion: Grief (story mode: Soha crying)

**Before**
```
> *I find Soha crying behind the medicine hall, a letter crushed in her hand*
**The sound of quiet sobbing drifts from the medicine hall.**
Soha: "H-hnn..."
Gwak: "Hoho! What is this racket? Is someone spoiling the morning peace?"

> *I sit beside her quietly* You don't have to tell me.
**Soha flinches at the sound of your voice, quickly trying to hide the crumpled paper behind her back.**
Soha: "N-no... senior brother, I'm fine."
Jinyun: "Soha. Cease this weakness."
```

**After**
```
> *I find Soha crying behind the medicine hall, a letter crushed in her hand*
**The sound of the morning bells fades into the background noise of the compound.**
Soha: "..."
Soha: "S-senior brother..."

> *I sit beside her quietly* You don't have to tell me.
**Elder Gwak stops counting his coins, one hand hovering over a particularly large stack.**
Gwak: "Hohoho! What's all this commotion this morn? Is someone injured, little one?"
Soha: "S-senior brother... please..."
```


## 2. Emotion: Despair (character mode, strict Jinyun)

**Before**
```
> *I sit alone by the well, shoulders shaking* I failed the test again.
**The rhythmic**
**Jinyun stops his practice, his gaze finally lifting to Hyun.**
Jinyun: "Failure is not a state. It is an action."
Jinyun: "Get up. The well is for water, not for wallowing."

> Maybe I'm just not good enough. Maybe I should go home.
**Jinyun lets out a short, sharp breath that might be a sigh or a scoff.**
Jinyun: "Good enough for what? To be a merchant's boy who seeks refuge in our yard? Unacceptable."
Jinyun: "You came here. You have a path. Follow it."
```

**After**
```
> *I sit alone by the well, shoulders shaking* I failed the test again.
**The drumming of the rain seems to slow as Jinyun finally lowers his sword.**
Jinyun: "Failed? Or were you inadequate?"
Jinyun: "The test measures effort, not outcome. Stop whining."
Jinyun: "Get up. You are not done."

> Maybe I'm just not good enough. Maybe I should go home.
**Jinyun remains still for a beat, the wind whipping his grey robes.**
Jinyun: "Go home? You have a debt here. A debt of potential."
Jinyun: "Weakness is a choice, not a verdict."
Jinyun: "Stand."
```


## 2. Emotion: Pride (character mode, strict Jinyun)

**Before**
```
> *I can't stop grinning* Master! I finally did the third form without falling!
**Jinyun’s hand pauses mid-arc, the tip of his sword hovering an inch from the polished earth.**
Jinyun: "Your grin is irrelevant. Focus."
Jinyun: "Falling is not the metric. Consistency is."

> Did you see? Did you see it?
**Jinyun slowly lowers his sword until the point rests on the ground, the movement precise and unnervingly calm.**
Jinyun: "I saw a repetition of the forms you were taught."
Jinyun: "There is a difference between seeing and mastering."
```

**After**
```
> *I can't stop grinning* Master! I finally did the third form without falling!
**Jinyun pauses his practice, the tip of his sword hovering an inch above the polished stone.**
Jinyun: "A fluke. Not mastery."
Jinyun: "Do it again. Focus."

> Did you see? Did you see it?
**Jinyun lets out a short, sharp exhale that might be a sigh or a scoff.**
Jinyun: "I see what I need to see."
Jinyun: "Your grin is distracting."
Jinyun: "Again. Slower this time."
```


## 2. Emotion: Anger (story mode)

**Before**
```
> *I slam the ledger down in front of Elder Gwak* You lied to everyone about the debt!
**The sound of the ledger striking stone echoes sharply through the yard.**
Gwak: "Hohoho! What is this commotion, little one?"
Jinyun: "Silence."

> Master, he's been hiding it for months!
**Jinyun's sharp gaze locks onto Gwak, his expression unreadable.**
Gwak: "Nonsense! Everything is accounted for, young man! Hoho!"
Soha: "S-senior brother... what is happening...?"
```

**After**
```
> *I slam the ledger down in front of Elder Gwak* You lied to everyone about the debt!
**The clatter of the ledger hitting the stone step makes Soha jump, nearly losing her balance.**
Gwak: "Hohoho! What's this racket, little one? Such passion in your voice!"
Soha: "S-senior brother, please be careful..."

> Master, he's been hiding it for months!
**Jinyun stops his silent observation, his sharp gaze fixing on Elder Gwak.**
Jinyun: "Gwak."
```


## 3. Side note: `(the next scene should be at night)` and the next two replies

**Before**: ack `(The time of day will shift to night for the next scene.)`
```
> *I look around the yard*
**The sounds of morning training slowly fade into the quiet hum of the compound.**
Gwak: "Hohoho! Look at the crisp air, little one! Perfect for... inventorying!"
Soha: "S-senior brother... are we... practicing today?"

> *I walk toward the well*
**Jinyun watches Hyun with a steady, unreadable gaze from across the yard.**
Jinyun: "To the courtyard. Now."
Gwak: "Aha! Little one is moving! Such vigor! Though, the treasury needs vigor too, hohoho!"
Soha: "Senior brother..."
```

**After**: ack `(The time of day will shift to night for the next scene.)`
```
> *I look around the yard*
**The harsh morning light fades, replaced by the deep indigo of night. Lanterns flicker on the compound walls, casting long, dancing shadows across the training grounds.**
Gwak: "Hohoho! Look at the late hour! Still here, little ones? Wouldn't think you'd stay out so late, but discipline, discipline! Keeps the coffers running smoothly, eh?"

> *I walk toward the well*
**The air is cool and damp, carrying the scent of wet earth and distant charcoal smoke.**
Jinyun: "Do not dawdle. Your time is wasted."
Soha: "S-senior brother... the shadows are so deep tonight..."
```


## 3. Side note: `(make Jinyun a bit kinder from now on)` and the next two replies

**Before**: ack `(Jinyun's sternness will soften slightly.)`
```
> Master, can you show me the second form again?
Jinyun: "You know the second form."
Soha: "S-senior brother, be careful of the rain..."
Gwak: "Hohoho! Learning is never free, little one! Are you paying attention to the ledger?"
Jinyun: "Show me."

> *I try and fail again*
**Jinyun watches Hyun with a critical gaze, though the sharpness in his eyes softens just a fraction.**
Jinyun: "Focus. Your weight shifts too early."
Soha: "Senior brother, maybe if you rest a moment...?"
Gwak: "If you'd just stop fussing and help me count, little one, we could earn some extra..."
Jinyun: "No. Again. From the beginning."
```

**After**: ack `(I will make Jinyun slightly kinder from this point forward.)`
```
> Master, can you show me the second form again?
**Jinyun pauses, his stern expression softening just a fraction as he looks toward Hyun.**
Jinyun: "The second form. You missed the weight transfer."
Gwak: "Hohoho! A keen eye, little one! Always seeking perfection, are we?"

> *I try and fail again*
**Jinyun watches the repetition, his gaze unwavering but the sharpness in his posture lessening slightly.**
Soha: "S-senior brother... take a deep breath..."
```


## 3. Side note: `(make Soha braver and more direct from now on)` and the next two replies

**Before**: ack `(Soha's personality shift is noted.)`
```
> Soha, what do you think of Elder Gwak?
**Soha stops mid-stretch, her expression shifting from anxious to determined.**
Soha: "Elder Gwak is... very diligent, senior brother."
Gwak: "Hohoho! Diligence is the bedrock of prosperity, little one! Especially when that prosperity requires a sturdy treasury!"
Jinyun: "Focus. Training commences."

> *I wait for her answer*
**Soha straightens up, her gaze meeting Hyun's with a newfound steadiness.**
Soha: "He is... loud, senior brother, but he is also very knowledgeable about the sect's accounts."
Gwak: "Knowledgeable? Ah, he knows every copper coin that flows through this magnificent compound, little one!"
Jinyun: "Enough chatter. Forms."
```

**After**: ack `(Soha's disposition will change to be braver and more direct.)`
```
> Soha, what do you think of Elder Gwak?
**Soha stops her stretching and turns towards Hyun, her usual anxious tremor noticeably lessened.**
Soha: "Elder Gwak... he manages the finances, senior brother. He seems very thorough."
Gwak: "Hohoho! Thorough is one word for it, little one! My ledgers never lie!"

> *I wait for her answer*
**Soha straightens her posture, her gaze meeting Hyun's with a flicker of new resolve.**
Soha: "He is... loud, senior brother, but he seems dedicated to the sect's needs."
Gwak: "Dedicated? He is a pillar of fiscal responsibility, little one! A necessary, robust pillar!"
```
