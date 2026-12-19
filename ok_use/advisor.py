"""inspect_window: what kind of app a window is, and which ok-use tools to use for it.

Agents call it once per new app instead of guessing; it costs a few hundred tokens and saves screenshots
(1,500-2,500 tokens each) wherever the accessibility tree can do the job.
"""
from __future__ import annotations

from . import win32 as w

BROWSERS = {'chrome.exe', 'msedge.exe', 'firefox.exe', 'brave.exe', 'opera.exe', 'vivaldi.exe', 'arc.exe',
            'chromium.exe', 'iexplore.exe', 'thorium.exe', 'waterfox.exe', 'librewolf.exe', 'zen.exe'}
GAME_CLASSES = ('unitywndclass', 'unrealwindow', 'sdl_app', 'glfw', 'waapplication window', 'valve001',
                'cryengine', 'launchunrealuesandbox', 'godot', 'gamewindow', 'd3d', 'dx11', 'ogl', 'opengl',
                'riotwindowclass', 'unityeditor')

PLAN = {
    'accessible_app': [
        'Read with find_elements (filter by name/role) and element_text: text instead of images, works while '
        'the window is covered.',
        'Act with element_action (invoke, toggle, select, expand, set_value): no coordinates, no mouse, and the '
        "user's foreground window is not taken.",
        'Enter text with set_value on the field (or set_text on the focused edit control) in one step, also '
        'several lines and also when asked to "type"; type_text only for short input.',
        'Use screenshot only to check layout or visuals, or when an element is missing or an action fails; '
        'then click/type_text with window=... (background mode first, mode="foreground" if ignored).',
    ],
    'no_tree': [
        'This app exposes no accessibility tree (custom-drawn, GPU-rendered, or a Qt 5 app without '
        'accessibility): use screenshot (window=..., small max_size to save tokens) and zoom for detail.',
        'Act with click/key/type_text/drag/scroll with window=...: background mode first, mode="foreground" '
        'if an action has no visible effect.',
    ],
    'sparse_tree': [
        'The accessibility tree is thin: try find_elements once for the controls you need; if they are not '
        'there, use screenshot + click/key/type_text with window=....',
        'Background mode (the default with window=...) first; if an action has no visible effect, retry with '
        'mode="foreground".',
    ],
    'tk_app': [
        'A Tk (tkinter) window: its accessibility tree shows little more than the window, and canvas content '
        'has none. Use screenshot (window=..., small max_size) to find what to click.',
        'Click and type with mode="foreground" from the start: Tk drops posted background clicks on canvases '
        '(only the first of a quick series registers). Put a predictable series of clicks in one batch call.',
    ],
    'game': [
        'No accessibility tree: use screenshot (window=..., small max_size to save tokens) and zoom for detail.',
        'Act with click/key/type_text/drag/scroll. Many games read the live mouse/keyboard state and ignore '
        'posted (background) input: use mode="foreground" when background input has no effect. drag already '
        'uses real input.',
        'Keys and clicks with real input stay down 0.05 s so games polling each frame see them; use key(hold=...) '
        'for longer presses (movement).',
    ],
    'user_browser': [
        "This is the user's own browser (their tabs and logins). Drive it with a Playwright script: "
        '`with ok_use.browser.session() as s:` attaches without a restart and ok-use approves the browser\'s '
        'remote-debugging prompt itself (playwright_env shows the interpreter and an example). Work in new tabs '
        "(s.page), pick the user's tabs with s.find_page(text), close what you opened, never browser.close().",
        'session() turns remote debugging on in the browser itself when it is off. If Playwright cannot be '
        'used: element_text(window=...) reads the page, find_elements + element_action act on links, buttons '
        'and fields; Chromium pages often ignore background posted input, so use mode="foreground".',
        "Use the window tools for what Playwright cannot reach: the browser's own prompts and native dialogs.",
    ],
    'session_browser': [
        "ok-use's own Playwright browser session: drive it with Playwright scripts (playwright_env), not with "
        'the window tools.',
        'Use the window tools only for what Playwright cannot reach: permission prompts, native file dialogs.',
    ],
    'chromium_app': [
        'An Electron/Chromium app: its accessibility tree usually describes the UI well. Use find_elements, '
        'element_text and element_action first.',
        'For clicks and typing by coordinates use mode="foreground": Chromium content often ignores posted '
        'background input.',
    ],
    'elevated': [
        'The window belongs to an elevated (admin) process and this server is not elevated: input and UI '
        'Automation are blocked. Run ok-use setup so the server runs elevated.',
    ],
}


def classify(desk, uia, window) -> dict:
    hwnd = desk.resolve(window)
    if not hwnd:
        raise ValueError('inspect_window needs a window')
    info = desk.describe(hwnd)
    cls, proc = info['class'].lower(), (info['process'] or '').lower()
    out = {'hwnd': hwnd, 'title': info['title'], 'process': info['process'], 'class': info['class'],
           'elevated': info['elevated'], 'controllable': info['controllable'], 'minimized': info['minimized']}
    if not info['controllable']:
        out.update(kind='elevated', plan=PLAN['elevated'])
        return out
    tree = uia.tree_summary(hwnd)
    out['accessibility'] = tree
    popups = w.owned_popups(hwnd)
    if popups:
        out['popups'] = [w.popup_info(p) for p in popups[:3]]
        out['popup_note'] = ('dialogs owned by this window are open: find_elements and element_text on the window '
                             'include them' + ('; it is blocked by a modal one' if w.modal_popup(hwnd) else ''))
    sessions = _session_pids()
    if proc in BROWSERS:
        kind = 'session_browser' if info['pid'] in sessions else 'user_browser'
    elif any(g in cls for g in GAME_CLASSES):
        kind = 'game'
    elif cls.startswith('tk'):  # TkTopLevel / TkChild
        kind = 'tk_app'
    elif tree['named'] <= 3 and tree['interactive'] <= 1:
        kind = 'no_tree'
    elif cls.startswith('chrome_widgetwin'):
        kind = 'chromium_app'
    elif tree['interactive'] < 3 or tree['named'] < 8:
        kind = 'sparse_tree'
    else:
        kind = 'accessible_app'
    out['kind'] = kind
    out['plan'] = PLAN[kind]
    if info['minimized']:
        out['note'] = 'Minimized: screenshots fail; window_action(action="show_noactivate") first.'
    return out


def _session_pids() -> set[int]:
    try:
        from . import browser
        return {int(s['pid']) for s in browser.list_sessions() if s.get('pid')}
    except Exception:  # noqa: BLE001
        return set()
