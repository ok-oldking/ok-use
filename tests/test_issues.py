"""Regression tests for GitHub issues #2-#10."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import win32con
import win32gui

from ok_use import uia as uia_mod
from ok_use import win32
from ok_use.client import Client, ToolError
from ok_use.control import Desktop
from ok_use.uia import (P_CONTROLTYPE, P_HAS_RANGE, P_HAS_VALUE, P_NAME, P_RANGE_VALUE, P_RECT, P_VALUE, ROLES,
                        Uia)


def element(props: dict):
    rect = SimpleNamespace(left=0, top=0, right=0, bottom=0)
    return SimpleNamespace(GetCachedPropertyValue=lambda p: props.get(p), CachedBoundingRectangle=rect,
                           CurrentBoundingRectangle=rect)


class PositionalArguments(unittest.TestCase):  # issue #2
    def test_positional_argument_raises_instead_of_becoming_path(self):
        client = Client.__new__(Client)
        client.call = Mock()
        with self.assertRaises(TypeError) as e:
            client.list_processes('chrome')
        self.assertIn('keyword arguments only', str(e.exception))
        client.call.assert_not_called()

    def test_keywords_and_path_still_work(self):
        client = Client.__new__(Client)
        client.call = Mock(return_value={})
        client.screenshot(window='x', path='a.png')
        client.call.assert_called_once_with('screenshot', path='a.png', window='x')


class SliderValue(unittest.TestCase):  # issue #4
    def line(self, role, text, number):
        props = {P_CONTROLTYPE: ROLES[role], P_NAME: 'Volume', P_HAS_VALUE: text is not None, P_VALUE: text,
                 P_HAS_RANGE: number is not None, P_RANGE_VALUE: number}
        return Uia(Mock())._line('e1', element(props), 1)

    def test_slider_prefers_the_live_range_value_over_stale_text(self):
        self.assertIn('value=76', self.line('slider', '39', 76.0))
        self.assertNotIn('39', self.line('slider', '39', 76.0))

    def test_text_fields_keep_their_text_value(self):
        self.assertIn('value="hello"', self.line('edit', 'hello', None))
        self.assertIn('value="12"', self.line('edit', '12', 3.0))

    def test_range_value_is_used_when_there_is_no_text(self):
        self.assertIn('value=5', self.line('spinner', None, 5.0))


class Cloaked(unittest.TestCase):  # issue #3
    def test_failed_query_is_unknown_not_uncloaked(self):
        with patch.object(win32.user32, 'IsWindow', return_value=True), \
                patch.object(win32.dwmapi, 'DwmGetWindowAttribute', return_value=-2147024809):
            self.assertIsNone(win32.cloak_state(123))
        with patch.object(win32.user32, 'IsWindow', return_value=False):
            self.assertIsNone(win32.cloak_state(123))

    def test_note_only_for_shell_cloaked(self):
        for bits, has_note in ((None, False), (0, False), (1, False), (2, True), (6, True)):
            with patch.object(win32, 'cloak_state', return_value=bits):
                self.assertEqual(bool(win32.cloaked_note(1)), has_note, bits)

    def test_real_windows_report_a_cloak_state(self):
        hwnds = win32.enum_windows()
        self.assertTrue(hwnds)
        self.assertEqual(win32.cloak_state(hwnds[0]), 0)  # a visible window on this desktop
        self.assertIsNone(win32.cloak_state(0x7FFFFFF0))  # no such window


class NativeControlHint(unittest.TestCase):  # issue #6
    def setUp(self):
        self.uia = Uia(Mock())
        self.uia._call = Mock(return_value=('Win32', 4, [(element({}), ROLES['button'])] * 4))
        self.uia._remember = Mock(return_value='e1')
        self.uia._line = Mock(return_value='e1 button "Close"')
        self.uia.desk.resolve = Mock(return_value=10)
        self.uia.desk.frame_note = Mock(return_value='')
        patches = [patch.object(win32.user32, 'GetAncestor', return_value=10),
                   patch.object(win32, 'owned_popups', return_value=[]),
                   patch.object(win32, 'cloaked_note', return_value=None),
                   patch.object(win32.user32, 'IsWindowVisible', return_value=True)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_titlebar_only_tree_points_to_list_controls(self):
        classes = {1: 'Edit', 2: 'Button', 3: 'WindowsForms10.EDIT.app.0', 4: 'Static', 5: 'Button'}
        with patch.object(win32, 'enum_children', return_value=list(classes)), \
                patch.object(win32, 'class_name', side_effect=classes.get):
            out = self.uia.find(window=10)
        self.assertIn('list_controls', out['hint'])

    def test_no_hint_for_chromium_render_children(self):
        with patch.object(win32, 'enum_children', return_value=[1]), \
                patch.object(win32, 'class_name', return_value='Chrome_RenderWidgetHostHWND'):
            out = self.uia.find(window=10)
        self.assertNotIn('hint', out)

    def test_filtered_search_never_adds_the_hint(self):
        with patch.object(win32, 'enum_children', return_value=[1, 2, 3, 4, 5, 6]) as children, \
                patch.object(win32, 'class_name', return_value='Edit'):
            out = self.uia.find(window=10, name='Close')
        self.assertNotIn('hint', out)
        children.assert_not_called()

    def test_cloaked_note_is_attached(self):
        with patch.object(win32, 'cloaked_note', return_value='other desktop'), \
                patch.object(win32, 'enum_children', return_value=[]):
            self.assertEqual(self.uia.find(window=10)['cloaked_note'], 'other desktop')


class ChromiumScroll(unittest.TestCase):  # issue #5
    def scroll(self, cls):
        desk = Desktop.__new__(Desktop)
        desk.lock = __import__('threading').Lock()
        desk.resolve = Mock(return_value=10)
        desk._mode = Mock(return_value='background')
        desk._client_point = Mock(return_value=(5, 5))
        desk._child_at = Mock(return_value=(11, 5, 5))
        with patch.object(win32, 'client_rect', return_value=(0, 0, 100, 100)), \
                patch.object(win32, 'window_dpi_factor', return_value=1.0), \
                patch.object(win32, 'class_name', return_value=cls), \
                patch('ok_use.control._post') as post:
            out = desk.scroll(5, 5, 'down', 2, 10, 'background')
        self.assertEqual(post.call_count, 2)
        return out

    def test_chromium_background_scroll_warns(self):
        self.assertIn('pagedown', self.scroll('Chrome_WidgetWin_1')['note'])

    def test_other_windows_have_no_note(self):
        self.assertNotIn('note', self.scroll('Notepad'))


class TextRange(unittest.TestCase):  # issue #7
    def read(self, source, raw, limit, bound):
        # Run the worker callback, including pattern lookup and document selection.
        uia = Uia(Mock())
        auto, doc = Mock(), Mock()
        pattern = doc.GetCurrentPattern.return_value.QueryInterface.return_value
        pattern.DocumentRange.GetText.side_effect = lambda count: raw[:count]
        uia._call = lambda fn: fn(Mock(), auto)
        if source == 'text':
            out = uia.text(element=uia._remember(doc, 10), max_chars=limit)
        else:
            root = auto.ElementFromHandle.return_value
            root.GetCurrentPattern.return_value = None
            root.FindAll.return_value = SimpleNamespace(Length=1, GetElement=lambda i: doc)
            out = uia.text(window=10, max_chars=limit, popups=False)
        pattern.DocumentRange.GetText.assert_called_once_with(bound + 1)
        self.assertEqual(out['source'], source)
        return out

    def test_exact_limit_and_overflow_including_hard_cap(self):
        for source in ('text', 'document'):
            for limit, bound in ((4000, 4000), (200000, 100000)):
                with self.subTest(source=source, limit=limit):
                    raw = 'a' * bound
                    self.assertNotIn('truncated', self.read(source, raw, limit, bound))
                    out = self.read(source, raw + '!', limit, bound)
                    self.assertTrue(out['truncated'])
                    self.assertEqual(out['text'], raw)

    def test_cleanup_cannot_hide_overflow_or_include_probe_character(self):
        for source in ('text', 'document'):
            for prefix in ('\r\n\n', '\ufffc', ' ' * 100):
                with self.subTest(source=source, prefix=prefix):
                    content = 'a' * (100 - len(prefix))
                    out = self.read(source, prefix + content + '!', 100, 100)
                    self.assertEqual(out, {'source': source, 'text': content, 'truncated': True})

    def test_utf16_probe_may_split_a_surrogate_pair(self):
        uia, doc = Uia(Mock()), Mock()
        uia._call = lambda fn: fn(Mock(), Mock())
        eid = uia._remember(doc, 10)
        pattern = doc.GetCurrentPattern.return_value.QueryInterface.return_value
        for size in (100, 101):
            raw = ('😀' * size).encode('utf-16-le')
            pattern.DocumentRange.GetText.side_effect = lambda n: raw[:2 * n].decode('utf-16-le', 'surrogatepass')
            out = uia.text(element=eid, max_chars=100)
            self.assertEqual(out['text'], '😀' * 100)
            self.assertEqual(bool(out.get('truncated')), size > 100)


class SetText(unittest.TestCase):  # issue #8
    def setUp(self):
        # A hidden, disposable window with a real caption, Edit and editable combo.
        cls = win32gui.WNDCLASS()
        cls.lpszClassName = 'Chrome_WidgetWin_ok_use_test'
        cls.hInstance = win32gui.GetModuleHandle(None)
        cls.lpfnWndProc = win32gui.DefWindowProc
        atom = win32gui.RegisterClass(cls)
        self.addCleanup(win32gui.UnregisterClass, cls.lpszClassName, cls.hInstance)
        self.root = win32gui.CreateWindow(atom, 'Original', 0, 0, 0, 100, 100, 0, 0, cls.hInstance, None)
        self.addCleanup(win32gui.DestroyWindow, self.root)
        self.desk = Desktop()

    def test_implicit_root_never_receives_settext(self):
        self.assertEqual(win32.focused_control(self.root), self.root)
        client = Client(local=True)
        with self.assertRaisesRegex(ToolError, 'set_value'):
            client.set_text(text='private', window=self.root)
        self.assertEqual(win32.window_text(self.root), 'Original')
        result = client.batch(steps=[{'tool': 'type_text', 'window': self.root, 'text': 'one\ntwo'},
                                     {'tool': 'type_text', 'window': self.root, 'text': 'next'}])
        self.assertEqual(result['ran'], 1)
        self.assertIn('set_value', result['steps'][0]['error'])

    def test_any_implicit_top_level_window_is_refused(self):
        for cls in ('Notepad', 'Qt6QWindowIcon', 'HwndWrapper[app]'):
            with self.subTest(cls=cls), patch.object(win32, 'class_name', return_value=cls), \
                    self.assertRaisesRegex(ValueError, 'rename the window'):
                self.desk.set_text('x', window=self.root)
        self.assertEqual(win32.window_text(self.root), 'Original')

    def test_native_fields_still_work(self):
        for cls, style in (('Edit', 0), ('ComboBox', win32con.CBS_DROPDOWN)):
            child = win32gui.CreateWindow(cls, '', win32con.WS_CHILD | style, 0, 0, 80, 20,
                                          self.root, 1, 0, None)
            edit = win32.combo_edit(child) if cls == 'ComboBox' else child
            for control in (child, None):
                with patch.object(win32, 'focused_control', return_value=child):
                    text = f'{cls} {control}'
                    out = self.desk.set_text(text, window=self.root, control=control)
                self.assertTrue(out['ok'])
                self.assertEqual(out['control'], edit)
                self.assertEqual(win32.control_text(edit), text)
        self.assertEqual(win32.window_text(self.root), 'Original')


class BackgroundInput(unittest.TestCase):
    def setUp(self):
        self.desk = Desktop()
        self.classes = {10: 'Chrome_WidgetWin_1', 11: 'Chrome_RenderWidgetHostHWND'}
        self.enterContext(patch.object(win32, 'is_window', return_value=True))
        self.enterContext(patch.object(win32, 'modal_popup', return_value=0))
        self.enterContext(patch.object(win32, 'class_name', side_effect=self.classes.get))
        self.enterContext(patch.object(win32, 'focused_control', return_value=11))
        self.post = self.enterContext(patch.object(win32, 'post'))

    def test_chromium_rejects_unsafe_input_before_first_post(self):  # issue #9
        for control in (None, 10, 11):
            for text in ('a\nb', 'a\rb', 'a\r\nb', 'x' * 12539, '😀' * 129):
                with self.subTest(control=control, size=len(text)), self.assertRaisesRegex(ValueError, 'set_value'):
                    self.desk.type_text(text, window=10, control=control)
        self.post.assert_not_called()

    def test_short_chromium_input_reports_unverified_posts(self):
        out = self.desk.type_text('a😀', window=10, mode='background')
        self.assertEqual([c.args[2] for c in self.post.call_args_list], [97, 0xd83d, 0xde00])
        self.assertEqual(out['chars'], 2)
        self.assertFalse(out['verified'])
        self.assertIn('element_text', out['note'])

    def test_chromium_limit_is_inclusive_and_background_only(self):
        self.desk.type_text('😀' * 128, window=10)
        self.assertEqual(self.post.call_count, 256)
        with patch.object(self.desk, '_prepare_foreground'), patch.object(win32, 'foreground_window', return_value=10), \
                patch.object(win32, 'open_popups', return_value=set()), patch.object(win32, 'type_unicode') as send:
            text = 'first\n' + 'a' * 500
            out = self.desk.type_text(text, window=10, mode='foreground')
        send.assert_called_once_with(text, 11, False)
        self.assertEqual(out['chars'], len(text))

    def test_long_chromium_setter_checks_the_full_range_once_written(self):
        uia, el, acc = Uia(Mock()), Mock(), Mock()
        el.CurrentFrameworkId = 'Chrome'
        el.CurrentNativeWindowHandle = 0
        el.CurrentControlType = ROLES['edit']
        value = 'a' * 10000 + '\n' + 'b' * 2538
        acc.accValue = Mock(return_value=value[:10000])
        acc.accValue.__setitem__ = Mock()
        uia._msaa_object = Mock(return_value=(acc, 0))
        pattern = el.GetCurrentPattern.return_value.QueryInterface.return_value
        read = pattern.DocumentRange.GetText
        read.side_effect = [value[:10000], value]
        with patch('ok_use.uia.time.sleep'):
            self.assertEqual(uia._background(Mock(), el, 10, 'set_value', value), 'MSAA put_accValue')
        acc.accValue.__setitem__.assert_called_once_with(0, value)
        self.assertEqual(read.call_count, 2)
        read.side_effect = None
        read.return_value = value + 'extra'
        with patch('ok_use.uia.time.monotonic', side_effect=[0, 1]), self.assertRaises(uia_mod.NoBackgroundPath):
            uia._background(Mock(), el, 10, 'set_value', value)

    def test_native_newlines_in_rich_edit_and_dialog(self):
        for cls, newline in (('RichEditD2DPT', [win32.WM_KEYDOWN, win32.WM_KEYUP]), ('Edit', [win32.WM_CHAR])):
            self.classes[11] = cls
            self.post.reset_mock()
            self.desk.type_text('a\r\nb', window=10, control=11)
            self.assertEqual([(c.args[1], c.args[2]) for c in self.post.call_args_list],
                             [(win32.WM_CHAR, 97), *((msg, 13) for msg in newline), (win32.WM_CHAR, 98)])

    def test_winui_activation_is_reported_without_restoring_focus(self):  # issue #10
        self.classes.update({10: 'Notepad', 11: 'Microsoft.UI.Content.DesktopChildSiteBridge'})
        with patch.object(self.desk, '_child_at', return_value=(11, 5, 5)), \
                patch.object(win32, 'focus_window') as focus, patch('ok_use.control.time.sleep'):
            for action in ('click', 'down', 'up'):
                with patch.object(win32, 'foreground_window', side_effect=[99, 99, 10]):
                    out = (self.desk.click(5, 5, window=10) if action == 'click' else
                           self.desk.mouse_button(action, x=5, y=5, window=10, mode='background'))
                self.assertTrue(out['foreground_changed'])
                self.assertIn('foreground', out['note'])
            focus.assert_not_called()
        self.assertFalse(self.desk.held)
        self.assertEqual([c.args[0] for c in self.post.call_args_list], [11] * 7)

    def test_chromium_clicks_keep_normal_result_when_foreground_is_stable(self):
        with patch.object(self.desk, '_child_at', return_value=(11, 5, 5)), patch('ok_use.control.time.sleep'):
            for button, count, before in (('left', 1, 10), ('left', 2, 99), ('right', 1, 99)):
                with patch.object(win32, 'foreground_window', return_value=before):
                    out = self.desk.click(5, 5, button, count, window=10, mode='background')
                self.assertNotIn('note', out)
                self.assertEqual(out['control'], 11)

    def test_user_switch_is_reported_without_moving_focus(self):
        with patch.object(self.desk, '_child_at', return_value=(11, 5, 5)), \
                patch.object(win32, 'foreground_window', side_effect=[99, 0, 42]), \
                patch.object(win32, 'focus_window') as focus, patch('ok_use.control.time.sleep'):
            out = self.desk.click(5, 5, window=10)
        focus.assert_not_called()
        self.assertEqual((out['foreground_before'], out['foreground_after']), (99, 42))


class ForegroundGiveBackTest(unittest.TestCase):
    """Foreground input on a window returns focus and the cursor to the user's window."""

    def setUp(self):
        self.popups = {7}
        self.menu = False
        patches = [patch.object(win32.user32, 'GetAncestor', return_value=10),
                   patch.object(win32.user32, 'SetCursorPos'),
                   patch.object(win32, 'is_window', return_value=True),
                   patch.object(win32, 'focus_window', return_value=True),
                   patch.object(win32, 'open_popups', side_effect=lambda h: set(self.popups)),
                   patch.object(win32, 'menu_or_capture', side_effect=lambda h: self.menu),
                   patch('ok_use.control.time.sleep')]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def give_back(self, foreground_now, before=99, keep_focus=False):
        with patch.object(win32, 'foreground_window', return_value=foreground_now):
            return Desktop._give_back(10, (before, (5, 6), {7}), {'mode': 'foreground'}, keep_focus)

    def test_restores_the_user_window_and_cursor(self):
        out = self.give_back(10)
        win32.focus_window.assert_called_once_with(99)
        win32.user32.SetCursorPos.assert_called_once_with(5, 6)
        self.assertTrue(out['focus_restored'])

    def test_keep_focus_target_already_in_front_and_user_switch_leave_focus_alone(self):
        for kwargs in ({'foreground_now': 10, 'keep_focus': True}, {'foreground_now': 10, 'before': 10},
                       {'foreground_now': 42}, {'foreground_now': 10, 'before': 0}):
            out = self.give_back(**kwargs)
            self.assertNotIn('focus_restored', out, kwargs)
        win32.focus_window.assert_not_called()
        win32.user32.SetCursorPos.assert_not_called()

    def test_open_menu_drop_down_or_new_popup_keeps_the_window_in_front(self):
        for menu, popups, reason in ((True, {7}, 'menu'), (False, {7, 8}, 'popup')):
            with self.subTest(reason=reason):
                self.menu, self.popups = menu, popups
                out = self.give_back(10)
                self.assertIn(reason, out['focus_kept'])
                self.assertNotIn('focus_restored', out)
        win32.focus_window.assert_not_called()
        win32.user32.SetCursorPos.assert_not_called()

    def test_a_popup_that_closed_does_not_keep_focus(self):
        self.popups = set()
        self.assertTrue(self.give_back(10)['focus_restored'])

    def test_foreground_key_gives_focus_back(self):
        desk = Desktop()
        with patch.object(desk, 'resolve', return_value=10), patch.object(desk, '_prepare_foreground'), \
                patch.object(win32, 'cursor_pos', return_value=(1, 2)), patch.object(win32, 'key_events'), \
                patch.object(win32, 'foreground_window', side_effect=[99, 10]):
            out = desk.key('enter', window=10, mode='foreground')
        win32.focus_window.assert_called_once_with(99)
        self.assertTrue(out['focus_restored'])


class ClickThroughPopups(unittest.TestCase):
    """Chromium shows a click-through status bubble whenever the cursor rests on a link once the window
    is active. It is not a popup the action opened, so foreground input must still give focus back."""

    def test_status_bubble_is_not_a_popup_but_a_drop_down_is(self):
        root, bubble, dropdown = 10, 20, 30
        ex = {bubble: 0x82000A0, dropdown: 0x8200000}  # ex-styles measured on Edge
        with patch.object(win32.user32, 'GetAncestor', side_effect=lambda h, flag: h), \
                patch.object(win32, 'enum_windows', return_value=[bubble, dropdown, root]), \
                patch.object(win32, 'class_name', return_value='Chrome_WidgetWin_1'), \
                patch.object(win32.user32, 'GetWindowLongPtrW', side_effect=lambda h, i: ex.get(h, 0)), \
                patch.object(win32.user32, 'GetWindow', side_effect=lambda h, i: root if h != root else 0), \
                patch.object(win32, 'window_rect', return_value=(0, 0, 500, 40)), \
                patch.object(win32, 'window_pid', return_value=(1, 2)):
            self.assertEqual(win32.owned_popups(root), [dropdown])
            self.assertEqual(win32.open_popups(root), {dropdown})


if __name__ == '__main__':
    unittest.main()
