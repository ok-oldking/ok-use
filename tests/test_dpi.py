import ctypes
import unittest
from ctypes import wintypes
from unittest.mock import patch

from ok_use import win32


class WindowDpi(unittest.TestCase):
    @unittest.skipUnless(ctypes.sizeof(win32.HANDLE) == 8, 'requires 64-bit handles')
    def test_high_monitor_handle_reaches_shcore(self):
        # Exercise real ctypes conversion even on machines with small monitor handles.
        with patch.object(win32.user32, 'GetDpiForWindow', return_value=96), \
                patch.object(win32.user32, 'MonitorFromWindow', return_value=0xffffffff80000001):
            self.assertGreater(win32.window_dpi_factor(1), 0)
        # A 32-bit argtype would silently truncate the handle instead of raising.
        self.assertIs(win32._get_dpi_for_monitor.argtypes[0], win32.HANDLE)

    def test_monitor_query_preserves_handle_and_scales_window_pixels(self):
        query = win32._get_dpi_for_monitor
        self.assertIs(win32.user32.MonitorFromWindow.restype, wintypes.HMONITOR)
        self.assertIs(query.restype, wintypes.LONG)
        self.assertEqual(query.argtypes, (wintypes.HMONITOR, ctypes.c_int, wintypes.PUINT, wintypes.PUINT))

        # A real monitor query can reject a synthetic handle and return the fallback.
        handle = wintypes.HMONITOR(0x123456789).value
        seen = []

        @ctypes.WINFUNCTYPE(query.restype, *query.argtypes)
        def get_dpi(mon, kind, dx, dy):
            seen.append((mon, kind))
            dx[0] = dy[0] = 144
            return 0

        with patch.object(win32.user32, 'GetDpiForWindow', return_value=96), \
                patch.object(win32.user32, 'MonitorFromWindow', return_value=handle), \
                patch.object(win32, '_get_dpi_for_monitor', get_dpi):
            self.assertAlmostEqual(win32.window_dpi_factor(1), 96 / 144)
        self.assertEqual(seen, [(handle, 0)])

    def test_failed_monitor_query_keeps_identity_scale(self):
        with patch.object(win32.user32, 'GetDpiForWindow', return_value=144), \
                patch.object(win32, '_get_dpi_for_monitor', return_value=-1):
            self.assertEqual(win32.window_dpi_factor(1), 1.0)
