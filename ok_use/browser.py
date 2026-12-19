"""Browser automation with Playwright (Python) over CDP: the default way to operate a browser.

Write an ordinary Playwright script and run it with this environment's Python. By default it attaches to
the user's own running Edge or Chrome (their tabs, logins and cookies):

    from ok_use.browser import session

    with session() as s:          # the user's own browser; s.page is a new tab
        s.page.goto("https://example.com")
        print(s.page.title())
    # leaving the block only disconnects; the browser and its tabs stay open

Attaching to the user's browser uses Chromium's "remote debugging for this browser instance" (Chrome 144+,
current Edge): once ticked at chrome://inspect/#remote-debugging (edge://inspect/... in Edge), it serves CDP
on 127.0.0.1 without restarting the browser and writes the endpoint to DevToolsActivePort in the profile
folder. session() ticks it itself when it is off (enable_remote_debugging, through the address bar and the
page's check box with UI Automation). The browser asks to allow every new debugging connection; ok-use
answers that dialog itself with UI Automation too (approve=True, the default).

session(own=True) or session(name=...) instead uses ok-use's own browser: a Chromium-family browser
(installed Edge or Chrome, or Playwright's bundled Chromium) started with --remote-debugging-port and its own
persistent profile in %LOCALAPPDATA%\\ok-use\\browsers\\<name>. session(cdp_url=...) attaches to any other
browser that already has a debugging port open.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'ok-use' / 'browsers'
DEFAULT = 'default'

EXAMPLE = '''from ok_use.browser import session

with session() as s:                      # the user's own Edge/Chrome; ok-use approves the debug prompt
    page = s.page                         # a new tab; s.find_page("github.com") picks one of the user's tabs
    page.goto("https://example.com")
    print(page.title())
    page.screenshot(path="example.png")
    page.close()                          # close the tabs you opened; never s.browser.close()
# session(own=True) uses ok-use's own persistent browser instead (no prompts, separate profile)
'''

# The user's own browsers: channel -> (process name, user data folder under %LOCALAPPDATA%, inspect URL).
USER_BROWSERS = {
    'msedge': ('msedge.exe', r'Microsoft\Edge\User Data', 'edge://inspect/#remote-debugging'),
    'chrome': ('chrome.exe', r'Google\Chrome\User Data', 'chrome://inspect/#remote-debugging'),
    'msedge-beta': ('msedge.exe', r'Microsoft\Edge Beta\User Data', 'edge://inspect/#remote-debugging'),
    'chrome-beta': ('chrome.exe', r'Google\Chrome Beta\User Data', 'chrome://inspect/#remote-debugging'),
    'brave': ('brave.exe', r'BraveSoftware\Brave-Browser\User Data', 'brave://inspect/#remote-debugging'),
}
# Button labels of the "Allow remote debugging?" dialog (the UI language decides which one shows). Compared
# after NFKC + casefold; an unlisted language still works through _Approver's layout check.
ALLOW_LABELS = {unicodedata.normalize('NFKC', t).casefold() for t in (
    'Allow', '允许', '允許', 'Zulassen', 'Erlauben', 'Autoriser', 'Permitir', 'Consenti', 'Toestaan', '許可',
    '許可する', '허용', 'Разрешить', 'Zezwalaj', 'Zezwól', 'İzin ver', 'Cho phép', 'Povolit', 'Povoliť', 'Tillåt',
    'Tillad', 'Tillat', 'Salli', 'Engedélyezés', 'Engedélyez', 'Permite', 'Дозволити', 'Να επιτρέπεται',
    'อนุญาต', 'Izinkan', 'Benarkan', 'السماح', 'אישור', 'אפשר', 'अनुमति दें', 'Payagan')}


# -- environment -------------------------------------------------------------------------
def _browsers_path() -> Path:
    env = os.environ.get('PLAYWRIGHT_BROWSERS_PATH')
    if env and env != '0':
        return Path(env)
    return Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'ms-playwright'


def _python() -> Path:
    python = Path(sys.executable)
    if python.name.lower() == 'pythonw.exe':  # the logon task runs pythonw; scripts want console output
        python = python.with_name('python.exe')
    return python


def channels() -> dict[str, str]:
    """Installed branded browsers that can be used as a session's channel."""
    roots = [os.environ.get(k) for k in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA')]
    candidates = {'msedge': r'Microsoft\Edge\Application\msedge.exe',
                  'chrome': r'Google\Chrome\Application\chrome.exe',
                  'msedge-beta': r'Microsoft\Edge Beta\Application\msedge.exe',
                  'chrome-beta': r'Google\Chrome Beta\Application\chrome.exe'}
    found = {}
    for channel, rel in candidates.items():
        for root in filter(None, roots):
            exe = Path(root) / rel
            if exe.exists():
                found[channel] = str(exe)
                break
    return found


def bundled_chromium() -> str | None:
    """Playwright's own Chromium (installed with `python -m playwright install chromium`)."""
    base = _browsers_path()
    builds = sorted(base.glob('chromium-*'), key=lambda p: int(p.name.split('-')[-1]) if p.name.split('-')[-1]
                    .isdigit() else 0, reverse=True)
    for build in builds:
        for rel in ('chrome-win64/chrome.exe', 'chrome-win/chrome.exe'):
            exe = build / rel
            if exe.exists():
                return str(exe)
    return None


def playwright_env() -> dict:
    try:
        from importlib.metadata import version
        pw_version = version('playwright')
    except Exception:  # noqa: BLE001
        pw_version = None
    python = _python()
    browsers_dir = _browsers_path()
    return {
        'python': str(python),
        'playwright_version': pw_version,
        'browsers_path': str(browsers_dir),
        'installed_browsers': sorted(p.name for p in browsers_dir.iterdir() if p.is_dir() and not p.name.startswith('.'))
        if browsers_dir.is_dir() else [],
        'bundled_chromium': bundled_chromium(),
        'channels': channels(),
        'user_browsers': user_browsers(),
        'sessions': list_sessions(),
        'run': f'"{python}" path\\to\\script.py',
        'cli': {
            'user': f'"{python}" -m ok_use browser user',
            'enable': f'"{python}" -m ok_use browser enable [--channel auto|msedge|chrome]',
            'start': f'"{python}" -m ok_use browser start [--name NAME] [--channel auto|msedge|chrome|chromium] '
                     '[--headless] [--url URL]',
            'status': f'"{python}" -m ok_use browser status',
            'stop': f'"{python}" -m ok_use browser stop [--name NAME]',
            'install_chromium': f'"{python}" -m playwright install chromium',
        },
        'how_to': [
            'Browser work is done with Playwright for Python scripts run with `python` above from your shell '
            '(no MCP calls per step).',
            '`with ok_use.browser.session() as s:` attaches to the user\'s own running Edge/Chrome (their tabs, '
            'logins, cookies) without restarting it. The browser asks to allow each debugging connection; ok-use '
            'presses Allow itself. s.page is a new tab; s.find_page(text) picks one of the user\'s tabs by URL or '
            'title; close the tabs you opened when done and leave the user\'s tabs as they were.',
            'session() starts the browser if it is closed and turns its remote debugging on when it is off (a '
            'setting kept in the profile; `ok-use browser enable` does only that). user_browsers above shows '
            'the current state.',
            '`session(own=True)` (or name=...) uses ok-use\'s own persistent browser instead: a separate '
            'profile, no prompts, headless possible. Use it for web work that must not touch the user\'s '
            'browser or its logins. It is started on first use and kept running, so tabs and logins persist.',
            's.browser, s.context and s.page are ordinary Playwright objects; s.new_page(url) opens a tab. '
            'session(cdp_url="http://127.0.0.1:N") attaches to any browser started with --remote-debugging-port=N.',
            'Never call browser.close() in scripts: on the user\'s browser it would close all their windows; on '
            'ok-use\'s own one it closes a browser other scripts reuse (stop that with `ok-use browser stop`).',
            'Session browsers run with the privileges of the script that started them; start them from your '
            'normal shell, not from an elevated one.',
            'The session browser is a normal window: ok-use window tools can screenshot or drive it too '
            '(e.g. native dialogs Playwright cannot reach).',
        ],
        'example': EXAMPLE,
    }


def install(browsers: list[str] | None = None) -> int:
    return subprocess.call([str(_python()), '-m', 'playwright', 'install', *(browsers or ['chromium'])])


# -- sessions ------------------------------------------------------------------------------
def _dir(name: str) -> Path:
    if not name or any(c in name for c in '\\/:*?"<>|') or name in ('.', '..'):
        raise ValueError(f'invalid session name {name!r}')
    return ROOT / name


def _record_path(name: str) -> Path:
    return _dir(name) / 'session.json'


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _version_info(cdp_url: str, timeout: float = 1.0) -> dict | None:
    try:
        with urllib.request.urlopen(cdp_url.rstrip('/') + '/json/version', timeout=timeout) as r:
            return json.loads(r.read().decode('utf-8'))
    except (OSError, ValueError):
        return None


def _resolve_exe(channel: str) -> str:
    if channel in ('auto', '', None):
        found = channels()
        for preferred in ('msedge', 'chrome'):
            if preferred in found:
                return found[preferred]
        channel = 'chromium'
    if channel == 'chromium':
        exe = bundled_chromium()
        if not exe:
            raise RuntimeError('Playwright Chromium is not installed: run '
                               f'"{_python()}" -m playwright install chromium, or use channel="msedge"')
        return exe
    found = channels()
    if channel in found:
        return found[channel]
    if os.path.isfile(channel):
        return channel
    raise RuntimeError(f'browser channel {channel!r} not found; available: chromium, {", ".join(found) or "-"}')


def status(name: str = DEFAULT) -> dict | None:
    """The running session's record (cdp_url, pid, channel, ...) or None when it is not running."""
    try:
        rec = json.loads(_record_path(name).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    info = _version_info(rec.get('cdp_url', ''))
    if not info:
        return None
    rec['browser_version'] = info.get('Browser')
    rec['running'] = True
    return rec


def list_sessions() -> list[dict]:
    out = []
    if ROOT.is_dir():
        for d in sorted(ROOT.iterdir()):
            if (d / 'session.json').exists():
                rec = status(d.name)
                out.append(rec or {'name': d.name, 'running': False, 'profile': str(d / 'profile')})
    return out


def start(name: str = DEFAULT, channel: str = 'auto', headless: bool = False, port: int | None = None,
          url: str | None = None, args: list[str] | None = None, timeout: float = 20.0) -> dict:
    """Start the named session's browser (or return it when already running).

    The browser is detached from the caller, so it outlives the script or shell that started it."""
    running = status(name)
    if running:
        return running
    exe = _resolve_exe(channel)
    profile = _dir(name) / 'profile'
    profile.mkdir(parents=True, exist_ok=True)
    port = port or _free_port()
    cmd = [exe, f'--remote-debugging-port={port}', '--remote-debugging-address=127.0.0.1',
           f'--user-data-dir={profile}', '--no-first-run', '--no-default-browser-check',
           '--disable-sync', '--disable-features=Translate', *(args or [])]
    if headless:
        cmd.append('--headless=new')
    cmd.append(url or 'about:blank')
    detached = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        proc = subprocess.Popen(cmd, creationflags=detached | 0x01000000,  # CREATE_BREAKAWAY_FROM_JOB
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                close_fds=True)
    except OSError:  # the caller's job does not allow breakaway
        proc = subprocess.Popen(cmd, creationflags=detached, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    cdp_url = f'http://127.0.0.1:{port}'
    deadline = time.monotonic() + timeout
    info = None
    while time.monotonic() < deadline:
        info = _version_info(cdp_url, 0.5)
        if info:
            break
        if proc.poll() is not None:
            raise RuntimeError(f'the browser exited with code {proc.returncode}; is the profile {profile} '
                               'already open in another browser window without a debugging port?')
        time.sleep(0.2)
    if not info:
        raise RuntimeError(f'the browser did not open its debugging port {port} within {timeout:.0f}s')
    rec = {'name': name, 'channel': channel, 'exe': exe, 'pid': proc.pid, 'port': port, 'cdp_url': cdp_url,
           'ws_url': info.get('webSocketDebuggerUrl'), 'profile': str(profile), 'headless': headless,
           'started_at': time.strftime('%Y-%m-%dT%H:%M:%S')}
    _record_path(name).write_text(json.dumps(rec, indent=2), encoding='utf-8')
    rec['browser_version'] = info.get('Browser')
    rec['running'] = True
    return rec


def stop(name: str = DEFAULT, timeout: float = 5.0) -> bool:
    """Close the named session's browser (gracefully over CDP, then by killing its process tree)."""
    rec = status(name)
    if not rec:
        return False
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            # Browser.close shuts the browser down cleanly (cookies flushed); Playwright's close() would only
            # disconnect from a browser it did not launch.
            p.chromium.connect_over_cdp(rec['cdp_url']).new_browser_cdp_session().send('Browser.close')
    except Exception:  # noqa: BLE001
        pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and _version_info(rec['cdp_url'], 0.3):
        time.sleep(0.2)
    if _version_info(rec['cdp_url'], 0.3):
        import psutil
        try:
            root = psutil.Process(int(rec['pid']))
            for p in root.children(recursive=True) + [root]:
                p.kill()
        except psutil.Error:
            pass
    return True


def delete_profile(name: str) -> None:
    """Stop the session and remove its profile (cookies, logins, history)."""
    stop(name)
    shutil.rmtree(_dir(name), ignore_errors=True)


# -- the user's own browser ------------------------------------------------------------------
def _port_open(port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=timeout):
            return True
    except OSError:
        return False


def _flag(cmdline: list[str], name: str) -> str | None:
    for i, a in enumerate(cmdline):
        if a.startswith(name + '='):
            return a.split('=', 1)[1].strip('"')
        if a == name and i + 1 < len(cmdline):
            return cmdline[i + 1]
    return None


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path)).rstrip('\\/')


def _profile_pids(entry: dict) -> set[int]:
    """Processes of this browser profile. The default profile's processes carry no --user-data-dir (or
    name the default folder), which keeps ok-use's own session browsers and test profiles apart from it."""
    import psutil
    want, default, out = _norm(entry['user_data_dir']), entry.get('default', False), set()
    for p in psutil.process_iter(['name', 'cmdline']):
        if (p.info.get('name') or '').lower() != entry['process']:
            continue
        data_dir = _flag(p.info.get('cmdline') or [], '--user-data-dir')
        if (data_dir is None and default) or (data_dir and _norm(data_dir) == want):
            out.add(p.pid)
    return out


def _listener_pid(port: int) -> int | None:
    try:
        import psutil
        for c in psutil.net_connections('tcp4'):
            if c.status == 'LISTEN' and c.laddr and c.laddr.port == port:
                return c.pid
    except Exception:  # noqa: BLE001  (access denied: fall back to the port check alone)
        pass
    return None


def _probe(entry: dict) -> dict:
    """Refresh running / remote_debugging / ws_url: remote debugging is on when DevToolsActivePort exists
    and its port is listening in this profile's browser process."""
    for k in ('port', 'ws_url'):
        entry.pop(k, None)
    pids = _profile_pids(entry)
    entry.update(running=bool(pids), remote_debugging=False)
    try:
        lines = (Path(entry['user_data_dir']) / 'DevToolsActivePort').read_text(encoding='utf-8').splitlines()
        port, path = int(lines[0]), lines[1].strip()
    except (OSError, ValueError, IndexError):
        return entry
    if pids and _port_open(port):
        owner = _listener_pid(port)
        if owner is None or owner in pids:
            entry.update(remote_debugging=True, port=port, ws_url=f'ws://127.0.0.1:{port}{path}')
    return entry


def _scheme(process: str) -> str:
    return 'edge' if 'msedge' in process else 'brave' if 'brave' in process else 'chrome'


def user_browsers() -> list[dict]:
    """The user's installed Edge/Chrome profiles: running or not, and whether remote debugging is on."""
    local = Path(os.environ.get('LOCALAPPDATA', Path.home()))
    exes = channels()
    out = []
    for channel, (process, rel, inspect_url) in USER_BROWSERS.items():
        data = local / rel
        if data.is_dir():
            out.append(_probe({'channel': channel, 'process': process, 'exe': exes.get(channel),
                               'user_data_dir': str(data), 'default': True, 'inspect_url': inspect_url}))
    return out


def custom_browser(user_data_dir: str, exe: str) -> dict:
    """A browser profile in another folder (a portable browser, a second profile started with
    --user-data-dir), described like user_browsers() entries."""
    process = Path(exe).name.lower()
    return _probe({'channel': 'custom', 'process': process, 'exe': exe, 'user_data_dir': str(user_data_dir),
                   'default': False, 'inspect_url': f'{_scheme(process)}://inspect/#remote-debugging'})


def _choose(channel: str | None, user_data_dir: str | None, exe: str | None) -> dict:
    if user_data_dir:
        if not exe:
            known = [b for b in user_browsers() if channel in ('auto', '', None, b['channel'])]
            exe = known[0]['exe'] if known else None
        if not exe:
            raise RuntimeError('pass exe= with user_data_dir=')
        return custom_browser(user_data_dir, exe)
    found = user_browsers()
    if channel not in ('auto', '', None):
        found = [b for b in found if b['channel'] == channel]
    found = [b for b in found if b['exe']]
    if not found:
        raise RuntimeError(f'no installed browser profile for channel {channel!r}; use session(own=True)')
    return (next((b for b in found if b['remote_debugging']), None) or next((b for b in found if b['running']), None)
            or found[0])


def _launch(entry: dict, *args: str) -> None:
    cmd = [entry['exe']] + ([] if entry.get('default') else [f'--user-data-dir={entry["user_data_dir"]}']) + list(args)
    subprocess.Popen(cmd, creationflags=0x00000008 | 0x00000200, close_fds=True,  # detached: outlives the caller
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _windows(entry: dict) -> set[int]:
    from . import win32 as w
    pids = _profile_pids(entry)
    return {h for h in w.enum_windows() if w.window_pid(h)[0] in pids}


def _wait(cond, timeout: float, step: float = 0.25):
    deadline = time.monotonic() + timeout
    while True:
        value = cond()
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(step)


def _ensure_running(entry: dict, timeout: float) -> None:
    if _probe(entry)['running']:
        return
    _launch(entry)
    if not _wait(lambda: _windows(entry), timeout):
        raise RuntimeError(f'{entry["exe"]} opened no window within {timeout:.0f}s')
    _wait(lambda: _probe(entry)['remote_debugging'], 3)  # a setting turned on earlier comes back with it


def user_browser(channel: str = 'auto', *, user_data_dir: str | None = None, exe: str | None = None,
                 enable: bool = True, timeout: float = 30.0) -> dict:
    """The user's browser to attach to: the first with remote debugging on (Edge, then Chrome, ...), else
    the running one, else the first installed. It is started normally when it is not running, and with
    enable=True remote debugging is turned on in it when it is off (enable_remote_debugging)."""
    entry = _choose(channel, user_data_dir, exe)
    if entry['remote_debugging']:
        return entry
    _ensure_running(entry, timeout)
    if entry['remote_debugging']:
        return entry
    if enable:
        return enable_remote_debugging(entry=entry, timeout=timeout)
    raise RuntimeError(f'{entry["channel"]} has remote debugging off: open {entry["inspect_url"]} there and allow '
                       f'it, or run `ok-use browser enable --channel {entry["channel"]}`')


class _Approver(threading.Thread):
    """Presses Allow on the browser's "allow remote debugging?" dialog while a connection is pending.

    Only windows of the browser profile's process that open after the connection started are searched, and
    only a button whose whole name is an Allow label is pressed, so page content and older windows are never
    touched."""
    BUTTON = re.compile(r'^(e\d+) button "([^"]*)"')
    QUESTION = ('?', '？', '؟')

    @staticmethod
    def _label(text: str) -> str:
        return unicodedata.normalize('NFKC', text).replace('\xa0', ' ').strip().casefold()

    def __init__(self, entry: dict, timeout: float):
        super().__init__(daemon=True, name='ok-use-approve-debugging')
        self.entry = entry
        self.deadline = time.monotonic() + timeout
        self.before = _windows(entry)
        self.stop_event = threading.Event()
        self.approved: list[dict] = []
        self.seen: list[dict] = []
        self.errors: list[str] = []

    def run(self):
        ok = None
        tries: dict[int, int] = {}
        while not self.stop_event.is_set() and time.monotonic() < self.deadline:
            try:
                for hwnd in _windows(self.entry) - self.before:
                    if tries.get(hwnd, 0) >= 20:
                        continue
                    tries[hwnd] = tries.get(hwnd, 0) + 1
                    if ok is None:
                        from .client import connect
                        ok = connect()
                    if self._approve(ok, hwnd):
                        tries[hwnd] = 99
            except Exception as e:  # noqa: BLE001  (a window closing mid-search, a busy UIA call)
                self.errors.append(str(e)[:200])
            self.stop_event.wait(0.25)

    def _approve(self, ok, hwnd: int) -> bool:
        from . import win32 as w
        found = ok.find_elements(window=hwnd, role='button', max_results=20)
        lines = list(found.get('elements', []))
        for popup in found.get('popups', []):
            lines += popup.get('elements', [])
        buttons = [m for m in map(self.BUTTON.match, lines) if m]
        names = [m.group(2) for m in buttons]
        allow = [m for m in buttons if self._label(m.group(2)) in ALLOW_LABELS]
        title = w.window_text(hwnd)
        if not allow and len(buttons) == 3 and title.strip().endswith(self.QUESTION):
            # A UI language whose label is not listed: the prompt is a question with the buttons
            # [Turn off in settings, Allow, Cancel] in every language seen (en, de, ja, zh, ko, pl, tr, ...).
            allow = [buttons[1]]
        for m in allow[:1]:
            entry = {'hwnd': hwnd, 'title': title, 'button': m.group(2)}
            self.approved.append(entry)  # before pressing: the connection completes the moment it is pressed
            try:
                ok.element_action(element=m.group(1), action='invoke')
            except Exception as e:  # noqa: BLE001
                if 'is gone' in str(e):  # pressing Allow closed the dialog before the action's own check
                    return True
                entry['focus'] = str(e)[:160]
                ok.element_action(element=m.group(1), action='invoke', allow_focus_change=True)
            for _ in range(10):  # the dialog closes once the connection is allowed
                if self.stop_event.is_set() or not w.is_window(hwnd) or not w.user32.IsWindowVisible(hwnd):
                    break
                time.sleep(0.1)
            else:
                entry['focus'] = True
                ok.element_action(element=m.group(1), action='invoke', allow_focus_change=True)
            return True
        if names:  # for the error message when no label matched (an untranslated UI language)
            self.seen.append({'title': w.window_text(hwnd), 'buttons': names})
        return False


def enable_remote_debugging(channel: str = 'auto', *, user_data_dir: str | None = None, exe: str | None = None,
                            entry: dict | None = None, timeout: float = 30.0) -> dict:
    """Turn on "Allow remote debugging for this browser instance" in the user's browser. The setting is kept
    in the profile, so this is needed once.

    Internal pages cannot be opened from the command line, so ok-use opens a new browser window, enters the
    inspect URL in its address bar and ticks the page's only check box, all with UI Automation in the
    background, then closes that window. Nothing depends on the UI language."""
    from . import win32 as w
    from .client import connect
    entry = entry or _choose(channel, user_data_dir, exe)
    if _probe(entry)['remote_debugging']:
        return {**entry, 'changed': False}
    _ensure_running(entry, timeout)
    if entry['remote_debugging']:
        return {**entry, 'changed': False}
    ok = connect()
    before = _windows(entry)
    _launch(entry, '--new-window', 'about:blank')
    new = _wait(lambda: _windows(entry) - before, timeout)
    if not new:
        raise RuntimeError(f'{entry["channel"]} opened no new window for {entry["inspect_url"]}')
    hwnd = next((h for h in w.enum_windows() if h in new), next(iter(new)))  # the topmost new window
    ticked = None
    try:
        edits = _wait(lambda: ok.find_elements(window=hwnd, role='edit', max_results=3).get('elements'), 10)
        if not edits:
            raise RuntimeError('the new browser window shows no address bar')
        ok.element_action(element=edits[0].split()[0], action='set_value', value=entry['inspect_url'])
        ok.key(window=hwnd, keys='enter')

        def checkbox():
            docs = ok.find_elements(window=hwnd, role='document', max_results=3).get('elements', [])
            if not any('://inspect/#remote-debugging' in d for d in docs):
                return None
            boxes = ok.find_elements(window=hwnd, role='checkbox', max_results=3).get('elements', [])
            # the check box can be disabled for a moment while the page loads
            return boxes if len(boxes) == 1 and not boxes[0].endswith(' disabled') else None
        boxes = _wait(checkbox, 15, 0.5)
        if not boxes:
            raise RuntimeError(f'{entry["inspect_url"]} did not show its remote debugging check box')
        ticked = boxes[0]
        if ' off' in ticked.split('"')[-1]:  # the state follows the quoted name; ticked already: just wait
            ok.element_action(element=ticked.split()[0], action='invoke')
        if not _wait(lambda: _probe(entry)['remote_debugging'], 10):
            raise RuntimeError(f'ticked {ticked}, but {entry["channel"]} did not open its debugging port')
    finally:
        try:
            w.post(hwnd, 0x0010)  # WM_CLOSE: only the window ok-use opened
        except Exception:  # noqa: BLE001
            pass
    return {**entry, 'changed': True, 'control': ticked}


@dataclass
class Session:
    playwright: Any
    browser: Any
    context: Any
    page: Any
    info: dict

    def find_page(self, text: str):
        """The first open tab whose URL or title contains text (tab order is not stable between scripts)."""
        for page in self.context.pages:
            if text in page.url or text in page.title():
                self.page = page
                return page
        raise LookupError(f'no open tab matches {text!r}: {[p.url for p in self.context.pages]}')

    def new_page(self, url: str | None = None):
        page = self.context.new_page()
        if url:
            page.goto(url)
        self.page = page
        return page


@contextmanager
def session(name: str | None = None, *, own: bool = False, cdp_url: str | None = None, channel: str = 'auto',
            headless: bool = False, new_page: bool | None = None, url: str | None = None, approve: bool = True,
            enable: bool = True, user_data_dir: str | None = None, exe: str | None = None,
            timeout: float = 60.0) -> Iterator[Session]:
    """Connect Playwright to a browser over CDP.

    Default: the user's own Edge/Chrome (user_browser(channel)): started if needed, remote debugging turned
    on in it when off (enable=False raises instead), and ok-use pressing Allow on the browser's
    remote-debugging prompt (approve=False leaves it to the user). user_data_dir= (with exe=) picks another
    profile folder of an installed browser. .page is a new tab so the
    user's tabs are left alone (find_page(text) picks one of them). own=True, a name or headless=True: ok-use's
    own persistent browser session (started if needed; channel then picks its exe); .page is its last tab.
    cdp_url: any browser with an open debugging port.

    Yields a Session with .browser, .context (the profile's default context), .page, .find_page(text) and
    .new_page(url). Exiting only disconnects; the browser stays open."""
    from playwright.sync_api import sync_playwright

    approver = None
    if cdp_url:
        info, target = {'cdp_url': cdp_url}, 'cdp'
    elif own or name is not None or headless:
        info, target = start(name or DEFAULT, channel=channel, headless=headless), 'own'
    else:
        info, target = user_browser(channel, user_data_dir=user_data_dir, exe=exe, enable=enable,
                                    timeout=timeout), 'user'
        info['cdp_url'] = info['ws_url']
        if approve:
            approver = _Approver(info, timeout)
            approver.start()
    info['target'] = target
    pw = sync_playwright().start()
    try:
        try:
            browser = pw.chromium.connect_over_cdp(info['cdp_url'], timeout=timeout * 1000)
        except Exception as e:
            if target == 'user':
                seen = ''
                if approver and approver.approved:
                    seen = f'; ok-use pressed {approver.approved}'
                elif approver:
                    seen = '; ok-use found no Allow prompt to press'
                    if approver.seen:
                        seen += f' (new windows and their buttons: {approver.seen[-3:]})'
                    if approver.errors:
                        seen += f' ({approver.errors[-1]})'
                raise RuntimeError(f'could not attach to {info["channel"]} at {info["cdp_url"]}: the browser did '
                                   f'not accept the debugging connection{seen}. {e}') from e
            raise
        finally:
            if approver:
                approver.stop_event.set()
        if approver:
            info['approved'] = approver.approved
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        pages = [p for p in context.pages if not p.url.startswith(('devtools://', 'chrome-extension://', 'edge://', 'chrome://'))]
        if new_page is None:
            new_page = target == 'user'
        page = context.new_page() if new_page or not pages else pages[-1]
        if url:
            page.goto(url)
        yield Session(pw, browser, context, page, info)
    finally:
        pw.stop()  # drops the connection; the browser process keeps running


def main(argv: list[str]) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog='ok-use browser', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=['user', 'enable', 'start', 'stop', 'status', 'env', 'install', 'delete'])
    parser.add_argument('--name', default=DEFAULT, help='session name (one profile and port per name)')
    parser.add_argument('--channel', default='auto',
                        help='auto (Edge, else Chrome, else bundled Chromium), msedge, chrome, chromium, or an exe path')
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--port', type=int, help='remote debugging port (default: a free port)')
    parser.add_argument('--url', help='page to open when starting')
    a = parser.parse_args(argv)
    if a.action == 'user':
        print(json.dumps(user_browsers(), indent=2))
    elif a.action == 'enable':
        print(json.dumps(enable_remote_debugging(a.channel), indent=2))
    elif a.action == 'start':
        print(json.dumps(start(a.name, a.channel, a.headless, a.port, a.url), indent=2))
    elif a.action == 'stop':
        print('stopped' if stop(a.name) else f'session {a.name!r} is not running')
    elif a.action == 'status':
        print(json.dumps(list_sessions(), indent=2))
    elif a.action == 'env':
        print(json.dumps(playwright_env(), indent=2))
    elif a.action == 'install':
        return install()
    elif a.action == 'delete':
        delete_profile(a.name)
        print(f'deleted session {a.name!r} and its profile')
    return 0
