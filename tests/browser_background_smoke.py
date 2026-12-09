"""Opt-in Windows integration test. Uses an isolated browser profile, never the user's browser.

Run: python tests/browser_background_smoke.py [chrome|edge] [--installed] [--remote]
"""
import ctypes
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes as wt
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

if '--installed' not in sys.argv:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ok_use import win32 as w
from ok_use.client import connect, ToolError
from playwright.sync_api import sync_playwright


class ForegroundEvents:
    def __init__(self):
        self.events = []
        self.ready = threading.Event()
        self.stop_poll = threading.Event()
        self.observed_foregrounds = []
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.poller = threading.Thread(target=self.poll, daemon=True)

    def poll(self):
        while not self.stop_poll.wait(.001):
            self.observed_foregrounds.append(w.foreground_window())

    def run(self):
        u = ctypes.WinDLL('user32', use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG,
                                          wt.LONG, wt.DWORD, wt.DWORD)
        @callback_type
        def callback(hook, event, hwnd, object_id, child_id, tid, timestamp):
            self.events.append((int(hwnd or 0), int(w.user32.GetAncestor(hwnd, 3) or 0),w.foreground_window()))
        u.SetWinEventHook.restype = wt.HANDLE
        u.SetWinEventHook.argtypes = [wt.DWORD, wt.DWORD, wt.HMODULE, callback_type,
                                     wt.DWORD, wt.DWORD, wt.DWORD]
        u.UnhookWinEvent.argtypes = [wt.HANDLE]
        self.tid = ctypes.windll.kernel32.GetCurrentThreadId()
        hook = u.SetWinEventHook(3, 3, None, callback, 0, 0, 0)
        assert hook, 'could not install foreground event observer'
        msg = wt.MSG()
        u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        self.ready.set()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.DispatchMessageW(ctypes.byref(msg))
        u.UnhookWinEvent(hook)

    def __enter__(self):
        self.thread.start()
        assert self.ready.wait(5)
        self.poller.start()
        return self

    def __exit__(self, *exc):
        ctypes.windll.user32.PostThreadMessageW(self.tid, 0x12, 0, 0)
        self.thread.join(5)
        self.stop_poll.set()
        self.poller.join(5)


def main():
    channel = sys.argv[1] if len(sys.argv) > 1 else 'edge'
    exe = {'chrome': r'C:\Program Files\Google\Chrome\Application\chrome.exe',
           'edge': r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'}[channel]
    root = Path(tempfile.mkdtemp(prefix='ok-use-background-'))
    fixture = root / 'fixture.html'
    fixture.write_text('''<!doctype html><meta charset="utf-8"><title>ok-use BG smoke fixture</title>
<label>Name<input id="person" aria-label="Name"></label>
<label>Notes<textarea id="notes" aria-label="Notes"></textarea></label>
<input aria-label="Read only" readonly value="unchanged">
<select id="country" aria-label="Country"><option>Japan</option><option>Norway</option></select>
<div role="tablist"><button role="tab" aria-selected="true">First</button>
<button role="tab" id="second" aria-selected="false" onclick="this.setAttribute('aria-selected','true')">Second</button></div>
<label><input type="checkbox" id="check">Enabled</label>
<button onclick="window.submissions++">Submit test</button>
<script>window.submissions=0;window.events=[];document.addEventListener('input',e=>events.push([e.type,e.target.id,e.target.value]));document.addEventListener('change',e=>events.push([e.type,e.target.id,e.target.value]));</script>
''', encoding='utf-8')
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    proc = subprocess.Popen([exe, '--user-data-dir='+str(root/'profile'), '--remote-debugging-port=0',
        '--no-startup-window', '--no-first-run', '--no-default-browser-check',
        '--disable-extensions', '--force-renderer-accessibility'], startupinfo=si,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        portfile = root/'profile'/'DevToolsActivePort'
        for _ in range(100):
            if portfile.exists():
                break
            time.sleep(.1)
        port = portfile.read_text().splitlines()[0]
        with sync_playwright() as pw, ForegroundEvents() as observer, ThreadPoolExecutor(max_workers=1) as calls:
            # CDP is used only to create/observe our own fixture. All tested actions go through ok-use.
            browser = pw.chromium.connect_over_cdp('http://127.0.0.1:'+port)
            session = browser.new_browser_cdp_session()
            with browser.contexts[0].expect_page() as created:
                session.send('Target.createTarget', {'url':fixture.as_uri(), 'newWindow':True, 'background':True})
            page = created.value
            page.wait_for_url('**/fixture.html')
            ok = connect(local=False if '--remote' in sys.argv else True)
            def call(method, **kwargs):
                return calls.submit(getattr(ok, method), **kwargs).result()
            hwnd = call('list_windows', query='ok-use BG smoke fixture')['windows'][0]['hwnd']
            before = w.foreground_window()
            assert before != hwnd

            def act(label, role, action, value=None):
                found = call('find_elements', window=hwnd, name=label, role=role, include_offscreen=True)['elements']
                exact = [line for line in found if '"'+label+'"' in line]
                assert len(exact) == 1, exact
                result = call('element_action', element=exact[0].split()[0], action=action, value=value)
                assert not result.get('foreground_restored'), result
                assert w.foreground_window() != hwnd
                return result

            act('Name','edit','set_value','Ada 王')
            act('Notes','edit','set_value','First line\nSecond line')
            act('Country','combobox','select','Norway')
            act('Country','combobox','select','Japan')
            act('Country','combobox','select','Norway')
            act('Second','tabitem','select')
            act('Enabled','checkbox','toggle')
            act('Submit test','button','invoke')
            # Already selected must not toggle it off.
            act('Second','tabitem','select')
            act('Country','combobox','select','Norway')
            try:
                act('Read only','edit','set_value','must fail')
            except ToolError:
                pass
            else:
                raise AssertionError('read-only field falsely reported success')
            actual = page.evaluate('''({name:person.value, notes:notes.value, country:country.value,
                selected:second.getAttribute('aria-selected'), checked:check.checked,
                submissions:submissions, readonly:document.querySelector('[readonly]').value, events:events})''')
            assert actual['name'] == 'Ada 王', actual
            assert actual['notes'] == 'First line\nSecond line', actual
            assert actual['country'] == 'Norway', actual
            assert actual['selected'] == 'true' and actual['checked'], actual
            assert actual['submissions'] == 1 and actual['readonly'] == 'unchanged', actual
            assert ['change','country','Norway'] in actual['events'], actual
            # Chromium emits synthetic EVENT_SYSTEM_FOREGROUND accessibility notifications when DOM
            # focus changes, even though GetForegroundWindow remains the user's app. Check actual OS
            # foreground inside the event callback and throughout the actions, not the notification hwnd.
            assert all(event[2] != hwnd for event in observer.events), observer.events
            assert hwnd not in observer.observed_foregrounds, 'test browser activated during actions'
            print(f'{channel}: PASS; text, multiline, dropdown, tab, checkbox, button, read-only failure; '
                  f'zero actual foreground activations ({len(observer.observed_foregrounds)} samples)', flush=True)
            browser.close()
    finally:
        import psutil
        if proc.poll() is None:
            for child in reversed(psutil.Process(proc.pid).children(recursive=True)):
                try:
                    child.terminate()
                except psutil.Error:
                    pass
            proc.terminate()


if __name__ == '__main__':
    main()
