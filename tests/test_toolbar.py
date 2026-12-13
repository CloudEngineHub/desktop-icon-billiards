"""The compact toolbar and hotkeys must survive a withdrawn Tk window."""
import tkinter as tk
import unittest
from itertools import pairwise

import win32con
import win32gui

from dib import config
from dib.hotkeys import Hotkeys
from dib.panel import MainPanel


class ToolbarTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)

    def test_only_exit_hotkey_is_enabled(self):
        hotkeys = Hotkeys()
        self.addCleanup(hotkeys.close)
        self.assertNotIn(config.HIDE_HOTKEY_ID, hotkeys.registered)
        self.assertIn(config.HOTKEY_ID, hotkeys.registered)
        self.root.withdraw()
        for identifier in (config.HIDE_HOTKEY_ID, config.HOTKEY_ID):
            win32gui.PostMessage(hotkeys.hwnd, win32con.WM_HOTKEY, identifier, 0)
        self.root.after(100, self.root.quit)
        self.root.mainloop()
        self.assertEqual(self.root.state(), 'withdrawn')
        self.assertEqual(hotkeys.pending.get_nowait(), config.HOTKEY_ID)
        self.assertTrue(hotkeys.pending.empty())

    def test_all_actions_are_visible_and_clickable_in_the_adaptive_toolbar(self):
        self.root.attributes('-alpha', 0.)
        self.root.tk.call('tk', 'scaling', 120 / 72)
        calls = []
        actions = {'guide': 'toggle_guide', 'felt': 'toggle_felt', 'white': 'white_ball', 'sound': 'sound',
                   'rank': 'toggle_rank', 'leaderboard': 'leaderboard', 'update': 'check_updates',
                   'donate': 'donate', 'restart': 'restart', 'quit': 'quit'}
        names = [*actions.values(), 'open_credit']
        callbacks = {name: lambda name=name: calls.append(name) for name in names}
        panel = MainPanel(self.root, config.VERSION, callbacks, config.DOUYIN_CREDIT)
        self.root.update()
        self.assertTrue(self.root.overrideredirect())
        self.assertEqual(set(panel.pills), set(actions))
        self.assertNotIn('hide', panel.pills)
        credit = next(widget for widget in panel.groups
                      if isinstance(widget, tk.Label) and widget.cget('text') == config.DOUYIN_CREDIT)
        buttons = [panel.pills[key] for key in actions]
        upper = [*buttons[:-2], credit]
        lower = [*panel.counters[:-1], *buttons[-2:]]
        for width in (1920, 640):
            with self.subTest(width=width):
                panel.fit_to_work_area((0, 0, width, 1040), 0, 0)
                self.root.update_idletasks()
                self.assertLessEqual(self.root.winfo_width(), width)
                self.assertLessEqual(max(w.winfo_rooty() + w.winfo_height() for w in upper),
                                     min(w.winfo_rooty() for w in lower))
                for row in (upper, lower):
                    for widget in row:
                        self.assertTrue(widget.winfo_ismapped())
                        x = widget.winfo_rootx() - self.root.winfo_rootx()
                        y = widget.winfo_rooty() - self.root.winfo_rooty()
                        self.assertGreaterEqual(min(x, y), 0)
                        self.assertLessEqual(x + widget.winfo_width(), self.root.winfo_width())
                        self.assertLessEqual(y + widget.winfo_height(), self.root.winfo_height())
                    for left, right in pairwise(row):
                        if left.winfo_rooty() + left.winfo_height() > right.winfo_rooty():
                            self.assertLessEqual(left.winfo_rootx() + left.winfo_width(), right.winfo_rootx())
                if width == 1920:
                    for row in (buttons[:-2], buttons[-2:]):
                        positions = [pill.winfo_rooty() for pill in row]
                        self.assertLessEqual(max(positions) - min(positions), 2)
                else:
                    self.assertGreater(credit.winfo_rooty(), buttons[0].winfo_rooty() + buttons[0].winfo_height())
                calls.clear()
                for widget in (*buttons, credit):
                    widget.event_generate('<ButtonPress-1>', x=1, y=1)
                    widget.event_generate('<ButtonRelease-1>', x=1, y=1)
                self.assertEqual(calls, names)


if __name__ == '__main__':
    unittest.main()
