"""Select real desktop lists and retain the cause of process access failures."""
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

from dib.overlay import _desktop_work_area, desktop_listview, item_rects, map_rect


class DesktopWindowTests(unittest.TestCase):
    def test_folder_browser_tiny_views_and_other_processes_cannot_win(self):
        classes = {100: 'Progman', 200: '_cls_shellbrowser_', 300: 'WorkerW', 400: 'WorkerW',
                   101: 'SHELLDLL_DefView', 201: 'SHELLDLL_DefView',
                   301: 'SHELLDLL_DefView', 401: 'SHELLDLL_DefView'}
        lists = {101: [110, 111], 201: [210], 301: [310], 401: [410]}
        counts = {110: 0, 111: 85, 210: 99, 310: 200, 410: 150}
        user32 = SimpleNamespace(GetShellWindow=Mock(return_value=100))

        def find(parent, previous, *_):
            children = lists[parent]
            index = children.index(previous) + 1 if previous else 0
            return children[index] if index < len(children) else 0

        with ExitStack() as stack:
            patches = {
                'ctypes.windll.user32': user32,
                'dib.overlay.monitors': Mock(return_value=(('primary', (0, 0, 2160, 1440),
                                                           (0, 0, 2160, 1368), 144, True),)),
                'dib.overlay.dpi_context': Mock(return_value=ExitStack()),
                'dib.overlay.win32gui.EnumWindows': lambda fn, arg: [fn(h, arg) for h in (200, 300, 400, 100)],
                'dib.overlay.win32gui.EnumChildWindows': lambda h, fn, arg: fn(h + 1, arg),
                'dib.overlay.win32gui.GetClassName': lambda h: classes[h],
                'dib.overlay.win32process.GetWindowThreadProcessId': lambda h: (1, 99 if h == 300 else 10),
                'dib.overlay.win32gui.FindWindowEx': find,
                'dib.overlay.win32gui.GetClientRect': lambda h: (0, 0, 1, 1) if h in (401, 410) else (0, 0, 4080, 1440),
                'dib.overlay.win32gui.ClientToScreen': lambda h, pt: (pt[0] - 1920, pt[1]),
                'dib.overlay.win32gui.IsWindowVisible': lambda h: True,
                'dib.overlay.listview_count': lambda h: counts[h],
                'dib.overlay.diag.log': Mock(),
            }
            for name, value in patches.items():
                stack.enter_context(patch(name, value))
            self.assertEqual(desktop_listview(), (101, 111))
            # A different full-size view must not take over while the Shell's view is tiny.
            with patch('dib.overlay.time.sleep'):
                with self.assertRaisesRegex(RuntimeError, '找不到覆盖主屏幕'):
                    desktop_listview(401)

    def test_only_the_shell_view_can_have_inset_edges_and_its_real_list_must_win(self):
        work = (0, 0, 2160, 1368)
        user32 = SimpleNamespace(GetShellWindow=Mock(return_value=100), GetSystemMetricsForDpi=Mock(return_value=26))
        # The left monitor starts at -1920. The desktop is one pixel short on the right,
        # and the populated list loses a scrollbar. The other lists are empty, tiny or foreign.
        bounds = {101: (0, 0, 4079, 1440), 110: (0, 0, 4080, 1440), 111: (0, 0, 4054, 1440),
                  112: (0, 0, 1, 1), 113: (0, 0, 4080, 1440)}
        counts = {110: 0, 111: 23, 112: 99, 113: 120}
        next_list = {0: 110, 110: 111, 111: 112, 112: 113}
        with ExitStack() as stack:
            patches = {
                'ctypes.windll.user32': user32,
                'dib.overlay.monitors': Mock(return_value=(('primary', (0, 0, 2160, 1440), work, 144, True),)),
                'dib.overlay.dpi_context': Mock(return_value=ExitStack()),
                'dib.overlay.win32gui.EnumWindows': lambda fn, arg: fn(100, arg),
                'dib.overlay.win32gui.EnumChildWindows': lambda h, fn, arg: fn(101, arg),
                'dib.overlay.win32gui.GetClassName': lambda h: 'Progman' if h == 100 else 'SHELLDLL_DefView',
                'dib.overlay.win32process.GetWindowThreadProcessId': lambda h: (1, 99 if h == 113 else 10),
                'dib.overlay.win32gui.FindWindowEx': lambda h, prev, *_: next_list.get(prev, 0),
                'dib.overlay.win32gui.GetClientRect': lambda h: bounds[h],
                'dib.overlay.win32gui.ClientToScreen': lambda h, pt: (pt[0] - 1920, pt[1]),
                'dib.overlay.win32gui.IsWindowVisible': lambda h: True,
                'dib.overlay.listview_count': lambda h: counts[h],
                'dib.overlay.diag.log': Mock(),
                'dib.overlay.time.sleep': Mock(),
            }
            for name, value in patches.items():
                stack.enter_context(patch(name, value))
            self.assertEqual(desktop_listview(101), (101, 111))
            with self.assertRaisesRegex(RuntimeError, '找不到覆盖主屏幕'):
                desktop_listview(201)
            self.assertEqual(patches['dib.overlay.time.sleep'].call_count, 4)
            self.assertIn('clients=', patches['dib.overlay.diag.log'].call_args.args[0])
            # An empty placeholder can appear before the Shell populates the icon list.
            counts[111] = 0
            with patch('dib.overlay.time.sleep', side_effect=lambda delay: counts.update({111: 23})) as sleep:
                self.assertEqual(desktop_listview(101), (101, 111))
                sleep.assert_called_once_with(.15)

    def test_drawable_work_area_clips_to_parent_and_rejects_large_gaps(self):
        work = (0, 0, 2160, 1368)
        origin = (-1920, 1)
        with patch('dib.overlay.ctypes.windll.user32.GetSystemMetricsForDpi', return_value=26):
            area = _desktop_work_area(work, (-1920, 1, 2159, 1440), 144)
            self.assertEqual(area, (0, 1, 2159, 1368))
            self.assertEqual(map_rect(area, (0, 0), origin), (1920, 0, 4079, 1367))
            for bounds in ((0, 0, 1, 1), (-1920, 0, 0, 1080), (0, 0, 1920, 1080)):
                self.assertIsNone(_desktop_work_area(work, bounds, 144))

    def test_denied_open_preserves_error_code_and_records_target(self):
        kernel = Mock()
        kernel.OpenProcess.return_value = 0
        with patch('dib.overlay.ctypes.WinDLL', return_value=kernel), \
                patch('dib.overlay.ctypes.get_last_error', return_value=5), \
                patch('dib.overlay.win32process.GetWindowThreadProcessId', return_value=(1, 123)), \
                patch('dib.overlay.diag.log') as log:
            with self.assertRaises(PermissionError) as caught:
                item_rects(456, [0])
        self.assertEqual(caught.exception.winerror, 5)
        self.assertIn('OpenProcess', str(caught.exception))
        self.assertIn('target_pid=123', log.call_args.args[0])
        kernel.VirtualAllocEx.assert_not_called()
