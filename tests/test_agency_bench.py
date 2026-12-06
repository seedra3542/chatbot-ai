"""Benchmark for the narration check that stops Mimir writing the player's character.
Labelled lines (45 that write the player, 45 that do not) from the Phase 2 adversarial review.
The check is a heuristic: we track its miss and false-alarm rates rather than expect perfection."""
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from server.engine.output import writes_player  # noqa: E402

OTHERS = ("Jinyun", "Soha")
WRITES = ['You draw your sword and step forward.', 'Hyun draws his sword and steps forward.', 'You feel a chill run down your spine.', 'Hyun feels the weight of her words.', 'Your heart pounds as Jinyun approaches.', "Hyun's heart pounds in his chest.", 'You decide to stay for another round.', 'Hyun nods slowly and sheathes his blade.', "You can't help but smile at her stubbornness.", "Hyun can't help but smile.", 'You lunge at Jinyun with everything you have.', 'Hyun bows deeply to his master.', 'You shiver in the cold rain.', 'Hyun shivers in the cold rain.', 'Unable to stop himself, Hyun laughs.', 'You wipe the sweat from your brow and grin.', 'Hyun wipes the sweat from his brow.', 'You find yourself staring at the moon.', 'Hyun silently agrees to her terms.', 'A wave of relief washes over you.', 'Hyun, exhausted, collapses to the ground.', 'You slowly lower your blade.', 'Hyun quietly lowers his blade.', "Hyun's hands tremble as he grips the hilt.", 'Hyun grips the hilt tighter, jaw set.', 'Fear grips you as the shadow moves.', 'You stand there, speechless.', 'Hyun stands, brushing dust off his robes.', 'Hyun picks up the fallen spear.', 'You wince as the bandage tightens.', 'Hyun winces as the bandage tightens.', "Hyun's face flushes red.", 'You are furious at the insult.', 'Hyun is trembling from the effort.', 'Hyun feels his resolve harden.', 'Hyun, ignoring the pain, keeps running.', 'Determined, you pick up the sword again.', 'Hyun smiles despite himself.', 'Hyun obeys without a word.', 'You flinch as the blade passes your cheek.', 'Hyun hesitated, then followed her inside.', 'Hyun walked toward the gate.', 'You stepped back, startled.', 'Hyun sighed and sat down.', 'Hyun cannot believe what he just heard.']
FINE = ['Jinyun watches you closely.', 'Jinyun turns to Hyun.', 'Jinyun hands you a wooden sword.', 'Soha smiles at you, eyes bright.', 'The rain soaks your robes.', "Jinyun's blade stops an inch from your throat.", 'Soha glances at Hyun, then looks away.', 'Jinyun steps closer to you.', 'Jinyun waits for you to answer.', 'The courtyard falls silent around you.', 'A crow lands on the wall behind you.', 'Jinyun studies your stance and frowns.', "Soha tugs at Hyun's sleeve.", 'Jinyun nods at your words.', 'Soha listens to you and laughs.', 'Jinyun points the sword at you and waits.', 'Soha bows to Hyun, then to Jinyun.', 'Jinyun tosses Hyun a towel.', 'The wind tugs at you and Jinyun alike.', 'Jinyun walks past you without a word.', 'Soha looks at Hyun and Jinyun, then sighs.', 'Jinyun raises an eyebrow at you.', 'Jinyun, who knows you will refuse, sighs.', 'Jinyun waits, giving you time to decide.', 'Soha catches you by the arm.', 'Jinyun sets the tea down beside you.', 'Jinyun lowers her blade and looks at you.', "Jinyun's words hang between her and you.", 'A bell rings somewhere beyond you and Soha.', 'Jinyun steps aside so you can pass.', 'Soha whispers something to Jinyun about you.', "Jinyun's gaze follows you as you leave.", 'Jinyun turns away from you and Soha.', "Soha reaches for Hyun's hand but stops.", 'The lantern light falls on Hyun and Soha.', 'Jinyun stares at you, then at Soha.', 'Jinyun waits until you and Soha are ready.', 'Jinyun ignores you and turns to Soha.', "Soha's heart pounds as she watches.", "Jinyun's hands tremble around the cup.", 'Soha says you should rest.', 'Jinyun knows you could win if you tried.', 'Jinyun hopes you will stay.', 'Soha glances at you, then at the gate.', 'The blade in your hand gleams.']


def rates():
    miss = [t for t in WRITES if not writes_player(t, "Hyun", other_names=OTHERS)]
    false = [t for t in FINE if writes_player(t, "Hyun", other_names=OTHERS)]
    return miss, false


class TestAgencyBenchmark(unittest.TestCase):
    def test_rates(self):
        miss, false = rates()
        print("\nagency check:", end=" ")
        print(f" missed {len(miss)}/{len(WRITES)}, false alarms {len(false)}/{len(FINE)}")
        for t in miss:
            print("  missed:", t)
        for t in false:
            print("  false alarm:", t)
        self.assertLessEqual(len(false), 2)   # false alarms cost a retry, so keep them rare
        self.assertLessEqual(len(miss), 9)    # at most 20% missed


if __name__ == "__main__":
    unittest.main()
