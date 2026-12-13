"""Sound events from actual table contacts."""
import unittest

from dib.table import BilliardsMotion


class TableAudioTests(unittest.TestCase):
    def setUp(self):
        self.game = BilliardsMotion((0, 0, 1600, 1000), [(64, 64)] * 3)
        self.events = []
        self.game.sound_sink = lambda kind, strength: self.events.append((kind, strength))

    def test_cue_only_sounds_at_contact_and_separating_overlap_is_silent(self):
        game = self.game
        strengths = []
        for charge in (0., .5, 1.):
            game.reset()
            self.events.clear()
            # The first substep corrects the overlap as the cue ball moves away.
            game.icons[0].x = game.white.x + game.white.radius + game.radius - 5
            game.aim_at(game.white.x - 100, game.white.y)
            game.aim_preview()
            game.shoot(charge)
            game.step(.04, .04)
            self.assertEqual(self.events, [])
            game.step(.043, .083)
            game.step(.01, .093)
            self.assertEqual([kind for kind, _ in self.events], ['cue'])
            strengths.append(self.events[0][1])
        self.assertTrue(0 < strengths[0] < strengths[1] < strengths[2] <= 1)

    def test_impacts_use_normal_speed_and_pockets_sound_only_once(self):
        game = self.game
        game.state = 'rolling'
        target, cushion, sinking = game.icons
        target.x = game.white.x + game.white.radius + target.radius + 1
        game.white.vx = game.height
        cushion.x = game.bounds[0] + cushion.radius + 1
        cushion.vx, cushion.vy = -game.height / 2, game.height
        sinking.x, sinking.y = game.pockets[1]
        sinking.vy = -game.height / 4
        game.step(.02, .02)
        game.step(.02, .04)
        self.assertCountEqual([kind for kind, _ in self.events], ['ball', 'rail', 'pocket'])
        strength = dict(self.events)
        self.assertTrue(0 < strength['pocket'] < strength['rail'] < strength['ball'] <= 1)
