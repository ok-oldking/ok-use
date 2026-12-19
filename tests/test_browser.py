"""Attaching Playwright to the user's browser: the parts that need no browser (prompt approval, profiles)."""
import unittest
from unittest.mock import Mock, patch

from ok_use import browser


def approver(windows_title: str):
    a = browser._Approver.__new__(browser._Approver)  # no thread, no window snapshot
    a.stop_event = Mock(is_set=Mock(return_value=True))
    a.approved, a.seen, a.errors = [], [], []
    return a, patch.multiple('ok_use.win32', window_text=Mock(return_value=windows_title),
                             is_window=Mock(return_value=False))


def ok_with(buttons: list[str]):
    ok = Mock()
    ok.find_elements.return_value = {'elements': [f'e{i} button "{b}" @[0, 0, 10, 10]'
                                                  for i, b in enumerate(buttons, 1)]}
    return ok


class AllowPrompt(unittest.TestCase):
    def press(self, title, buttons):
        a, patched = approver(title)
        ok = ok_with(buttons)
        with patched:
            pressed = a._approve(ok, 1)
        calls = [c.kwargs['element'] for c in ok.element_action.call_args_list]
        return pressed, calls, a

    def test_listed_labels_in_several_languages(self):
        for title, buttons, want in [
            ('Allow remote debugging?', ['Turn off in settings', 'Allow', 'Cancel'], 'e2'),
            ('リモート デバッグを許可しますか？', ['[設定] でオフにする', '許可する', 'キャンセル'], 'e2'),
            ('Uzaktan hata ayıklamaya izin verilsin mi?', ["Ayarlar'da kapatın", 'İzin ver', 'İptal'], 'e2'),
            ('Czy zezwalać na debugowanie zdalne?', ['Wyłącz w\xa0ustawieniach', 'Zezwalaj', 'Anuluj'], 'e2'),
        ]:
            pressed, calls, _ = self.press(title, buttons)
            self.assertTrue(pressed, title)
            self.assertEqual(calls[0], want, title)

    def test_unlisted_language_uses_the_dialog_layout(self):
        pressed, calls, a = self.press('Permitir depuración remota?', ['Desactivar', 'Xyz', 'Cancelar'])
        self.assertTrue(pressed)
        self.assertEqual(calls, ['e2'])
        self.assertEqual(a.approved[0]['button'], 'Xyz')

    def test_other_windows_are_left_alone(self):
        # a page or dialog with buttons but neither an Allow label nor the prompt's layout
        for title, buttons in [('Example - Google Chrome', ['Back', 'Reload', 'Accept cookies', 'Close']),
                               ('Save changes', ['Save', "Don't save", 'Cancel']),
                               ('Leave site?', ['Leave', 'Cancel'])]:
            pressed, calls, a = self.press(title, buttons)
            self.assertFalse(pressed, title)
            self.assertEqual(calls, [], title)
            self.assertEqual(a.seen[-1]['buttons'], buttons)

    def test_label_must_be_the_whole_name(self):
        pressed, calls, _ = self.press('Notifications', ['Allow notifications', 'Block'])
        self.assertFalse(pressed)
        self.assertEqual(calls, [])


class Profiles(unittest.TestCase):
    def procs(self, *cmdlines):
        out = []
        for pid, cmd in enumerate(cmdlines, 100):
            p = Mock(pid=pid)
            p.info = {'name': 'msedge.exe', 'cmdline': cmd}
            out.append(p)
        return out

    def test_default_profile_excludes_other_user_data_dirs(self):
        procs = self.procs(['msedge.exe'],
                           ['msedge.exe', r'--user-data-dir=C:\x\ok-use\browsers\default\profile'],
                           ['msedge.exe', '--type=renderer'],
                           [r'msedge.exe', '--user-data-dir', r'C:\temp\other'])
        default = {'process': 'msedge.exe', 'user_data_dir': r'C:\Users\u\AppData\Local\Microsoft\Edge\User Data',
                   'default': True}
        custom = {'process': 'msedge.exe', 'user_data_dir': r'C:\TEMP\other\\', 'default': False}
        with patch('psutil.process_iter', return_value=procs):
            self.assertEqual(browser._profile_pids(default), {100, 102})
            self.assertEqual(browser._profile_pids(custom), {103})

    def test_probe_reads_devtools_active_port(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'DevToolsActivePort'), 'w', encoding='utf-8') as f:
                f.write('9333\n/devtools/browser/abc\n')
            entry = {'process': 'msedge.exe', 'user_data_dir': d, 'default': False}
            with patch.object(browser, '_profile_pids', return_value={7}), \
                    patch.object(browser, '_port_open', return_value=True), \
                    patch.object(browser, '_listener_pid', return_value=7):
                self.assertEqual(browser._probe(entry)['ws_url'], 'ws://127.0.0.1:9333/devtools/browser/abc')
            with patch.object(browser, '_profile_pids', return_value={7}), \
                    patch.object(browser, '_port_open', return_value=True), \
                    patch.object(browser, '_listener_pid', return_value=8):  # another program owns the port
                self.assertFalse(browser._probe(entry)['remote_debugging'])
                self.assertNotIn('ws_url', entry)


if __name__ == '__main__':
    unittest.main()
