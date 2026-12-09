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


if __name__ == '__main__':
    unittest.main()
