"""Offline checks for sample mixing and the WinMM worker. Never open a real device."""
import ctypes
import threading
import unittest
from array import array
from unittest.mock import Mock, patch

import win32event

from dib.audio import BLOCK, BUFFER_COUNT, GAPS, MAX_VOICES, RATE, Mixer, SoundPlayer
from dib.table import BilliardsMotion


class AudioTests(unittest.TestCase):
    def test_independent_contacts_in_one_frame_keep_their_sample_offsets(self):
        mixer = Mixer()
        for delay, pair in ((0., (1, 2)), (.004, (2, 3)), (.009, (1, 2)), (.013, (3, 4))):
            mixer.play('ball', .4, 10. + delay, pair)
        frames = 3 * BLOCK
        for _ in range(3):
            mixer.render(BLOCK)
        self.assertEqual([frames - pos for _, _, pos, _ in mixer.voices],
                         [0, round(.004 * RATE), round(.013 * RATE)])
        self.assertEqual(len({id(take) for _, take, _, _ in mixer.voices}), 3)

    def test_repeat_cannot_displace_an_independent_pair_in_a_later_cluster(self):
        for block in (BLOCK, 2 * BLOCK):
            with self.subTest(block=block):
                mixer = Mixer()
                for when, pair, strength in ((0., 'A', .4), (0., 'B', .5),
                                             (.010, 'A', .9), (.010, 'C', .7), (.010, 'D', .65),
                                             (.010, 'E', .3)):
                    mixer.play('ball', strength, when, pair)
                for _ in range(2 * BLOCK // block):
                    mixer.render(block)
                self.assertEqual(mixer.last, {('ball', 'A'): 0., ('ball', 'B'): 0.,
                                              ('ball', 'C'): .010, ('ball', 'D'): .010})
                self.assertEqual(len(mixer.voices), 4)

    def test_discarded_hit_does_not_silence_the_next_hit_during_a_dense_break(self):
        for rail_ms in (26, 28):  # The rail takes the last slot before or after B.
            with self.subTest(rail_ms=rail_ms):
                mixer = Mixer()
                for ms in range(0, 21, 4):
                    for pair in range(2):
                        mixer.play('ball', .8, ms / 1000, (ms, pair))
                for ms in (0, 6, 12):
                    mixer.play('rail', .8, ms / 1000, ms)
                for _ in range(3):
                    mixer.render(BLOCK)
                self.assertEqual(len(mixer.voices), MAX_VOICES - 1)
                mixer.play('ball', .02, .025, 'A')
                mixer.play('rail', .04, rail_ms / 1000, 'C')
                mixer.play('ball', .035, .027, 'B')
                mixer.play('ball', .9, .038, 'B')
                mixer.render(BLOCK)
                self.assertEqual(len(mixer.voices), MAX_VOICES)
                self.assertIn(('rail', 'C'), mixer.last)
                self.assertNotIn(('ball', 'B'), mixer.last)
                mixer.render(BLOCK)
                self.assertEqual(mixer.last['ball', 'B'], .038)
                self.assertTrue(any(priority == (False, .9, 'ball') for priority, *_ in mixer.voices))

    def test_break_keeps_a_cluster_of_impacts_even_at_low_frame_rate(self):
        for fps in (30, 60):
            with self.subTest(fps=fps):
                table = BilliardsMotion((0, 0, 1920, 1040), [(64, 64)] * 45)
                mixer = Mixer()
                table.sound_sink = lambda kind, level, m=mixer, t=table: m.play(kind, level, *t.sound_contact)
                table.aim_at(table.white.x + 300, table.white.y)
                table.shoot(1., 0.)
                for frame in range(1, round(.3 * fps) + 1):
                    table.step(1 / fps, frame / fps)
                    remaining = RATE // fps
                    while remaining:
                        size = min(BLOCK, remaining)
                        mixer.render(size)
                        remaining -= size
                contacts = [t for (kind, _), t in mixer.last.items() if kind == 'ball']
                self.assertGreaterEqual(len(contacts), 10)
                self.assertGreater(len(set(contacts)), 6)

    def test_bursts_keep_the_strongest_take_and_mix_with_headroom(self):
        mixer = Mixer()
        self.assertEqual(set(mixer.samples), set(GAPS))
        for kind, takes in mixer.samples.items():
            self.assertTrue(takes, kind)
            self.assertTrue(all(any(take) for take in takes), kind)
        mixer.play('ball', .15)
        mixer.play('ball', 1.)
        mixer.play('ball', .5)
        loud = mixer.samples['ball'][-1]
        self.assertEqual(array('h', mixer.render(BLOCK, 50)), array('h', (int(x * .5) for x in loud[:BLOCK])))
        mixer.play('ball', 1.)  # Still inside the 16 ms contact window.
        mixer.render(1)
        self.assertEqual(len(mixer.voices), 1)
        mixer.clear()
        for kind in GAPS:
            mixer.samples[kind] = [array('h', [30000, -30000]) * RATE]
        for _ in range(3):
            for kind in GAPS:
                mixer.play(kind, 1.)
            pcm = array('h', mixer.render(RATE // 20))
            self.assertGreater(pcm[0], 30000)
            self.assertLess(pcm[0], 32767)
            self.assertEqual(pcm[0], -pcm[1])
            self.assertLessEqual(len(mixer.voices), MAX_VOICES)
        mixer.clear()
        self.assertEqual(mixer.render(BLOCK), bytes(2 * BLOCK))

    def test_failed_thread_start_allows_close_or_retry_at_the_same_volume(self):
        for retry in (False, True):
            with self.subTest(retry=retry), patch('dib.audio.diag.log') as log, \
                    patch('dib.audio.ctypes.WinDLL') as device:
                player = SoundPlayer()
                opened = threading.Event()
                device.return_value.waveOutOpen.side_effect = lambda *args, ready=opened: ready.set() or 6
                try:
                    with patch('threading.Thread.start', side_effect=RuntimeError("can't start new thread")):
                        player.set_volume(30)
                    log.assert_called_once()
                    self.assertTrue(player.unavailable)
                    self.assertIsNone(player._thread)
                    player.play('cue', 1.)
                    self.assertFalse(player._pending)
                    if retry:
                        player.set_volume(30)
                        self.assertTrue(opened.wait(1))
                        self.assertTrue(player._thread.is_alive())
                finally:
                    player.close()
                if retry:
                    self.assertFalse(player._thread.is_alive())

    def test_muted_start_and_recovery_after_device_loss(self):
        api = Mock()
        for call in (api.waveOutPrepareHeader, api.waveOutReset, api.waveOutUnprepareHeader, api.waveOutClose):
            call.return_value = 0
        ready, failed, resumed, released = (threading.Event() for _ in range(4))
        played = []
        returned = set()
        player = SoundPlayer()

        def open_output(*args):
            ready.set()
            return 0

        def write(handle, pointer, size):
            if not failed.is_set():
                return 6  # MMSYSERR_NODRIVER
            header = pointer._obj
            address = ctypes.addressof(header)
            played.append(ctypes.string_at(header.data, header.length))
            header.flags |= 1  # WHDR_DONE
            win32event.SetEvent(player._wake)
            if len(returned) == BUFFER_COUNT and address in returned:
                resumed.set()
            returned.add(address)
            return 0

        api.waveOutOpen.side_effect = open_output
        api.waveOutWrite.side_effect = write
        api.waveOutClose.side_effect = lambda handle: released.set() or 0
        with patch('dib.audio.ctypes.WinDLL', return_value=api), \
                patch('dib.audio.diag.log', side_effect=lambda msg: failed.set()):
            try:
                player.play('cue', 1.)
                api.waveOutOpen.assert_not_called()
                player.set_volume(30)
                self.assertTrue(ready.wait(1))
                player.play('cue', 1.)
                self.assertTrue(failed.wait(1))
                self.assertTrue(player.unavailable)
                released.clear()
                player.clear()
                player.play('ball', .8)
                self.assertTrue(resumed.wait(1))
                self.assertFalse(player.unavailable)
                self.assertTrue(any(any(block) for block in played))
                player.set_volume(0)
                self.assertTrue(released.wait(1))
            finally:
                player.close()
            self.assertFalse(player._thread.is_alive())
