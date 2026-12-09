import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ok_use.uia import Uia, UiaError, NoBackgroundPath, P_HAS_SELITEM, P_SELECTED, ROLES


class BackgroundActions(unittest.TestCase):
    def setUp(self):
        self.uia = Uia(Mock())
        self.el = SimpleNamespace(CurrentNativeWindowHandle=0, CurrentControlType=ROLES['tabitem'],
                                  CurrentFrameworkId='Chrome', GetCurrentPropertyValue=Mock())
        self.acc = Mock()
        self.uia._msaa_object = Mock(return_value=(self.acc, 0))

    def test_chromium_selection_invokes_instead_of_only_focusing(self):
        state = {P_HAS_SELITEM: True, P_SELECTED: False}
        self.el.GetCurrentPropertyValue.side_effect = lambda p: state.get(p)
        self.acc.accDoDefaultAction.side_effect = lambda c: state.update({P_SELECTED: True})
        self.assertEqual(self.uia._background(None, self.el, 7, 'select', None), 'MSAA accDoDefaultAction')
        self.acc.accSelect.assert_not_called()

    def test_ignored_selection_is_an_error(self):
        self.el.GetCurrentPropertyValue.side_effect = lambda p: p == P_HAS_SELITEM
        with patch('ok_use.uia.time.monotonic', side_effect=[0, 1]):
            with self.assertRaises(UiaError):
                self.uia._background(None, self.el, 7, 'select', None)

    def test_selected_item_is_not_toggled_off(self):
        self.el.GetCurrentPropertyValue.return_value = True
        self.assertEqual(self.uia._background(None, self.el, 7, 'select', None), 'already selected')
        self.acc.accDoDefaultAction.assert_not_called()

    def test_text_setter_uses_checked_property_and_waits(self):
        self.acc.accValue = Mock()
        self.acc.accValue.__setitem__ = Mock()
        self.acc.accValue.side_effect = ['', 'Ada']
        with patch('ok_use.uia.time.sleep'):
            self.uia._background(None, self.el, 7, 'set_value', 'Ada')
        self.acc.accValue.__setitem__.assert_called_once_with(0, 'Ada')
        self.assertEqual(self.acc.accValue.call_count, 2)

    def test_noop_text_setter_cannot_report_success(self):
        self.acc.accValue = Mock(return_value='old')
        self.acc.accValue.__setitem__ = Mock()
        with patch('ok_use.uia.time.monotonic', side_effect=[0, 1]):
            with self.assertRaises(UiaError):
                self.uia._background(None, self.el, 7, 'set_value', 'new')

    def test_text_setter_propagates_hresult_failure(self):
        self.acc.accValue = Mock()
        self.acc.accValue.__setitem__ = Mock(side_effect=OSError('provider failure'))
        with self.assertRaises(OSError):
            self.uia._background(None, self.el, 7, 'set_value', 'Ada')

    def test_native_selection_never_requests_focus(self):
        self.el.CurrentFrameworkId = 'WPF'
        state = {P_HAS_SELITEM: True, P_SELECTED: False}
        self.el.GetCurrentPropertyValue.side_effect = lambda p: state.get(p)
        self.acc.accSelect.side_effect = lambda flags, c: state.update({P_SELECTED: True})
        self.uia._background(None, self.el, 7, 'select', None)
        self.acc.accSelect.assert_called_once_with(2, 0)

    def test_combo_value_is_not_ignored(self):
        self.el.CurrentControlType = ROLES['combobox']
        self.uia._msaa_combo = Mock(return_value='combo')
        self.assertEqual(self.uia._background(None, self.el, 7, 'select', 'Norway'), 'combo')
        self.uia._msaa_combo.assert_called_once_with(self.el, self.acc, 0, 'Norway', 7)

    def test_ambiguous_combo_never_chooses_an_arbitrary_option(self):
        self.el.CurrentControlType = ROLES['combobox']
        self.acc.accValue.return_value = 'Japan'
        option = Mock()
        option.accName.return_value = 'Norway'
        option.accRole.return_value = 34
        self.uia._msaa_children = Mock(return_value=[(option, 0), (option, 1)])
        with self.assertRaises(UiaError):
            self.uia._msaa_combo(self.el, self.acc, 0, 'Norway', 7)
        option.accDoDefaultAction.assert_not_called()

    def test_combo_matches_the_exact_name_and_verifies_result(self):
        self.acc.accValue.side_effect = ['Japan', 'Japan', 'Norway']
        prefix, exact = Mock(), Mock()
        prefix.accName.return_value, prefix.accRole.return_value = 'Norway extended', 34
        exact.accName.return_value, exact.accRole.return_value = 'Norway', 34
        self.uia._msaa_children = Mock(return_value=[(prefix, 0), (exact, 0)])
        with patch('ok_use.uia.time.sleep'):
            self.uia._msaa_combo(self.el, self.acc, 0, 'Norway', 7)
        prefix.accDoDefaultAction.assert_not_called()
        exact.accDoDefaultAction.assert_called_once_with(0)

    def test_closed_combo_uses_background_typeahead_without_opening_popup(self):
        self.acc.accValue.side_effect = ['Japan', 'Norway']
        self.el.CurrentHasKeyboardFocus = True
        self.uia._msaa_children = Mock(return_value=[])
        with patch('ok_use.uia.w.foreground_window', return_value=3), patch('ok_use.uia.time.sleep'):
            self.assertEqual(self.uia._msaa_combo(self.el, self.acc, 0, 'Norway', 7),
                             'MSAA combo typeahead')
        self.acc.accDoDefaultAction.assert_not_called()
        self.uia.desk.type_text.assert_called_once_with(
            'Norway', window=7, mode='background')

    def test_typeahead_never_types_when_combo_did_not_take_focus(self):
        self.acc.accValue.return_value = 'Japan'
        self.acc.accState.return_value = 0
        self.el.CurrentHasKeyboardFocus = False
        self.uia._msaa_children = Mock(return_value=[])
        with patch('ok_use.uia.w.foreground_window', return_value=3), patch('ok_use.uia.time.sleep'), \
                patch('ok_use.uia.time.monotonic', side_effect=[0, 1]):
            with self.assertRaisesRegex(UiaError, 'nothing was typed'):
                self.uia._msaa_combo(self.el, self.acc, 0, 'Norway', 7)
        self.uia.desk.type_text.assert_not_called()

    def test_rich_edit_multiline_readback_is_not_truncated(self):
        value = 'a\nb\nc'
        self.el.CurrentNativeWindowHandle = 5
        stored = value.replace('\n', '\r\n')
        with patch('ok_use.uia.w.class_name', return_value='RICHEDIT50W'), \
                patch('ok_use.uia.w.is_combo', return_value=False), patch('ok_use.uia.w.set_edit_text'), \
                patch('ok_use.uia.w.control_text', side_effect=lambda h, limit: stored[:limit]):
            self.assertEqual(self.uia._background(None, self.el, 7, 'set_value', value), 'WM_SETTEXT')

    def test_allow_focus_change_falls_back_when_background_is_unverified(self):
        self.uia._element = Mock(return_value=(self.el, 7))
        self.uia._call = lambda fn, *args: fn(None, None)
        self.uia._background = Mock(side_effect=NoBackgroundPath('not applied'))
        self.uia._uia_pattern = Mock(return_value='SetValue')
        self.uia._line = Mock(return_value='e1 edit')
        with patch('ok_use.uia.w.foreground_window', return_value=3), \
                patch.object(self.uia, '_restore', return_value=True), patch('ok_use.uia.time.sleep'):
            self.assertEqual(self.uia.act('e1', 'set_value', 'Ada', allow_focus_change=True)['via'], 'SetValue')
            with self.assertRaises(NoBackgroundPath):
                self.uia.act('e1', 'set_value', 'Ada')

    def test_autocomplete_search_text_cannot_be_reported_as_selection(self):
        self.acc.accValue.return_value = 'Japan'
        self.uia._msaa_children = Mock(return_value=[])
        self.el.GetCurrentPropertyValue.return_value = 'autocomplete=list;expanded=false'
        with self.assertRaisesRegex(UiaError, 'autocomplete option'):
            self.uia._msaa_combo(self.el, self.acc, 0, 'Norway', 7)
        self.acc.accSelect.assert_not_called()
        self.uia.desk.type_text.assert_not_called()

    def test_background_browser_combo_never_opens_a_popup(self):
        self.el.CurrentControlType = ROLES['combobox']
        self.el.GetCurrentPropertyValue.return_value = 0
        for action in ('invoke', 'expand'):
            self.assertIsNone(self.uia._background(None, self.el, 7, action, None))
        self.acc.accSelect.assert_not_called()
        self.acc.accDoDefaultAction.assert_not_called()

    def test_default_mode_never_uses_uia_fallback(self):
        self.uia._element = Mock(return_value=(self.el, 7))
        self.uia._call = lambda fn, *args: fn(None, None)
        self.uia._background = Mock(return_value=None)
        self.uia._uia_pattern = Mock()
        with patch('ok_use.uia.w.foreground_window', return_value=3), patch.object(self.uia, '_restore'):
            with self.assertRaises(UiaError):
                self.uia.act('e1', 'set_value', 'Ada')
        self.uia._uia_pattern.assert_not_called()

    def test_restore_does_not_steal_from_user_selected_app(self):
        with patch('ok_use.uia.w.foreground_window', return_value=99), \
                patch('ok_use.uia.w.user32.GetAncestor', return_value=99), \
                patch('ok_use.uia.w.focus_window') as focus, patch('ok_use.uia.time.sleep'):
            self.assertFalse(self.uia._restore(3, 7))
            focus.assert_not_called()

    def test_unexpected_activation_is_error_and_restored_even_on_failure(self):
        self.uia._element = Mock(return_value=(self.el, 7))
        self.uia._call = lambda fn, *args: fn(None, None)
        self.uia._background = Mock(side_effect=OSError('failed after activation'))
        with patch('ok_use.uia.w.foreground_window', return_value=3), \
                patch.object(self.uia, '_restore', return_value=True) as restore:
            with self.assertRaises(OSError):
                self.uia.act('e1', 'set_value', 'Ada')
            restore.assert_called_once_with(3, 7)

    def test_background_activation_is_not_reported_as_success(self):
        self.uia._element = Mock(return_value=(self.el, 7))
        self.uia._call = lambda fn, *args: fn(None, None)
        self.uia._background = Mock(return_value='MSAA')
        with patch('ok_use.uia.w.foreground_window', return_value=3), \
                patch.object(self.uia, '_restore', return_value=True), patch('ok_use.uia.time.sleep'):
            with self.assertRaisesRegex(UiaError, 'unexpectedly activated'):
                self.uia.act('e1', 'set_value', 'Ada')

    def test_newline_normalization_does_not_reject_multiline_text(self):
        self.uia._wait_value(lambda: 'first\r\nsecond', 'first\nsecond')

    def test_restore_ignores_a_popup_the_target_already_had_in_front(self):
        # Edge opens an owned popup that takes the foreground when its window is created.
        with patch('ok_use.uia.w.user32.GetAncestor', return_value=7), \
                patch('ok_use.uia.w.foreground_window', return_value=7), \
                patch('ok_use.uia.w.focus_window') as focus, patch('ok_use.uia.time.sleep'):
            self.assertFalse(self.uia._restore(5, 7))
            focus.assert_not_called()

    def test_restore_reports_nothing_when_the_foreground_did_not_change(self):
        with patch('ok_use.uia.w.user32.GetAncestor', side_effect=lambda h, f: h), \
                patch('ok_use.uia.w.foreground_window', return_value=3), \
                patch('ok_use.uia.w.focus_window') as focus, patch('ok_use.uia.time.sleep'):
            self.assertFalse(self.uia._restore(3, 7))
            focus.assert_not_called()

    def test_background_action_locks_the_foreground_and_unlocks_on_error(self):
        self.uia._element = Mock(return_value=(self.el, 7))
        self.uia._call = lambda fn, *args: fn(None, None)
        self.uia._background = Mock(side_effect=OSError('provider failure'))
        with patch('ok_use.uia.w.user32.LockSetForegroundWindow', return_value=1) as lock, \
                patch('ok_use.uia.w.foreground_window', return_value=3), patch.object(self.uia, '_restore'):
            with self.assertRaises(OSError):
                self.uia.act('e1', 'set_value', 'Ada')
        self.assertEqual([c.args[0] for c in lock.call_args_list], [1, 2])

    def test_listbox_selects_by_exact_text_and_notifies_the_owner(self):
        sent = []
        sel = {}

        def send(hwnd, msg, wparam=0, lparam=0):
            sent.append((hwnd, msg, wparam))
            if msg == 0x01A2:
                return 1  # LB_FINDSTRINGEXACT: Banana is item 1
            if msg == 0x0186:
                sel[wparam] = True
            if msg == 0x0187:
                return int(sel.get(wparam, False))
            return 0
        with patch('ok_use.uia.w.send', side_effect=send), \
                patch('ok_use.uia.w.user32.GetWindowLongW', return_value=0x0001), \
                patch('ok_use.uia.w.user32.GetParent', return_value=9), \
                patch('ok_use.uia.w.user32.GetDlgCtrlID', return_value=4):
            self.assertEqual(Uia._listbox_select(5, 'Banana'), 'LB_SETCURSEL')
        self.assertIn((5, 0x0186, 1), sent)
        self.assertIn((9, 0x0111, (1 << 16) | 4), sent)  # WM_COMMAND, LBN_SELCHANGE

    def test_listbox_without_the_item_has_no_message_path(self):
        err = 2 ** 64 - 1
        with patch('ok_use.uia.w.send', return_value=err):
            self.assertIsNone(Uia._listbox_select(5, 'Durian'))

    def test_non_chromium_combo_is_unverified_not_a_com_error(self):
        self.el.CurrentFrameworkId = 'WPF'
        self.acc.accValue.side_effect = OSError('Member not found')
        with self.assertRaises(NoBackgroundPath):
            self.uia._msaa_combo(self.el, self.acc, 0, 'Norway', 7)


class Popups(unittest.TestCase):
    def test_owned_popups_follow_the_owner_chain_and_skip_noise(self):
        from ok_use import win32 as w
        owners = {10: 1, 11: 10, 12: 1, 13: 99, 14: 1}  # 11 is owned by a popup; 13 belongs to another window
        classes = {10: 'Chrome_WidgetWin_1', 11: '#32770', 12: 'tooltips_class32', 13: '#32770', 14: 'Small'}
        rects = {10: (0, 0, 300, 200), 11: (0, 0, 100, 80), 14: (0, 0, 2, 2)}
        with patch.object(w, 'enum_windows', return_value=[11, 10, 12, 13, 14, 1]),                 patch.object(w.user32, 'GetAncestor', side_effect=lambda h, f: h),                 patch.object(w.user32, 'GetWindow', side_effect=lambda h, f: owners.get(h, 0)),                 patch.object(w, 'class_name', side_effect=lambda h: classes.get(h, 'Main')),                 patch.object(w, 'window_rect', side_effect=lambda h: rects.get(h, (0, 0, 50, 50))):
            self.assertEqual(w.owned_popups(1), [11, 10])

    def test_element_action_refuses_a_window_blocked_by_a_modal_dialog(self):
        uia = Uia(Mock())
        uia._element = Mock(return_value=(Mock(), 7))
        uia._background = Mock()
        with patch('ok_use.uia.w.modal_popup', return_value=9), patch('ok_use.uia.w.window_text', return_value='Save'):
            with self.assertRaisesRegex(UiaError, 'blocked by modal popup 9'):
                uia.act('e1', 'invoke')
        uia._background.assert_not_called()

    def test_background_input_refuses_a_window_blocked_by_a_modal_dialog(self):
        from ok_use.control import Desktop
        with patch('ok_use.control.w.modal_popup', return_value=9), patch('ok_use.control.w.window_text', return_value=''):
            with self.assertRaisesRegex(ValueError, 'blocked by modal popup 9'):
                Desktop._mode(Mock(), 7, 'background')
            self.assertEqual(Desktop._mode(Mock(), 7, 'foreground'), 'foreground')


if __name__ == '__main__':
    unittest.main()
