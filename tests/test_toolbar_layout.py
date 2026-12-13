"""Toolbar geometry with real Tk fonts and an independent, hidden window."""
import tkinter as tk
import unittest

from dib import config
from dib.panel import MainPanel


class ToolbarLayoutTests(unittest.TestCase):
    def make_panel(self, scale):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        root.tk.call('tk', 'scaling', 96 * scale / 72)
        callbacks = dict.fromkeys(('restart', 'quit', 'sound', 'open_credit'), lambda: None)
        panel = MainPanel(root, config.VERSION, callbacks, config.DOUYIN_CREDIT)
        panel.set_look('rank', '排名 关')
        panel.time_value.set('01:23')
        panel.count_value.set('12/45')
        panel.remaining_value.set('33')
        return panel

    def test_narrow_screen_fits_the_counters_actions_and_label_changes(self):
        for scale in (1.5, 2):
            panel = self.make_panel(scale)
            for width in (640, 768):
                for text in ('检查中…', '检查更新'):
                    with self.subTest(scale=scale, width=width, text=text):
                        panel.set_look('update', text)
                        x, y = panel.fit_to_work_area((-width, 0, 0, 720), -1, 719)
                        self.assertGreaterEqual(x, -width)
                        self.assertGreaterEqual(y, 0)
                        self.assertLessEqual(x + panel.root.winfo_reqwidth(), 0)
                        self.assertLessEqual(y + panel.root.winfo_reqheight(), 720)
                        self.assertGreater(int(panel.groups[-1].grid_info()['row']), 0)
                        if scale == 2 and width == 640:
                            self.assertGreater(int(panel.counters[-1].grid_info()['row']), 0)

    def test_wide_monitor_restores_two_rows_and_keeps_a_valid_corner(self):
        panel = self.make_panel(1.5)
        panel.fit_to_work_area((0, 0, 640, 720))
        panel.set_look('sound', '音效 开', 'on')
        self.assertEqual(panel.fit_to_work_area((0, 0, 1920, 1040), 100, 90), (100, 90))
        for groups in (panel.groups, panel.counters):
            self.assertEqual({int(widget.grid_info()['row']) for widget in groups}, {0})
            self.assertLessEqual(sum(widget.winfo_reqwidth() for widget in groups),
                                 groups[0].master.winfo_reqwidth())
        self.assertEqual(panel.pills['sound'].cget('text'), '音效 开')
        self.assertIs(panel.pills['quit'].master, panel.pills['restart'].master)
        self.assertTrue(panel.root.overrideredirect())
