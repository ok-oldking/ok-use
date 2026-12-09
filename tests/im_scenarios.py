"""QQ and WeChat scenarios for background_matrix.py, against the signed-in clients that are already running.

Safe by construction: only the navigation tabs and the search box are touched (the search text is cleared
again), screenshots are compared as pixels and never saved next to the repo, and no chat content is printed.
Chat inputs and Send buttons are never looked up."""
from pathlib import Path
import tempfile
import time

from ok_use import win32 as w
from foreground import StepFailed, Target, Unsupported

SHOTS = Path(tempfile.mkdtemp(prefix='ok-use-im-'))


def _main_window(process, titles, classes=None):
    for h in w.enum_windows():
        if not w.user32.IsWindowVisible(h) or w.user32.IsIconic(h):
            continue
        try:
            import psutil
            name = psutil.Process(w.window_pid(h)[0]).name().lower()
        except Exception:  # noqa: BLE001
            continue
        if name == process and w.window_text(h) in titles and (not classes or w.class_name(h) in classes):
            return h
    return 0


def _first(ctx, hwnd, names, role):
    for name in names:
        lines = [line for line in ctx.elements(hwnd, name=name, role=role) if f'"{name}"' in line]
        if lines:
            return name
    return None


def wechat(ctx):
    hwnd = _main_window('weixin.exe', ('Weixin', '微信')) or _main_window('wechat.exe', ('WeChat', '微信'))
    if not hwnd:
        raise Unsupported('WeChat is not running with its main window open (not minimized)')
    ctx.target = Target([hwnd], [w.window_pid(hwnd)[0]])
    ctx.sentinel.take_foreground()
    ctx.step('find elements', lambda: f"{len(ctx.elements(hwnd, interactive_only=True))} interactive")
    search = _first(ctx, hwnd, ('Search', '搜索'), 'edit')
    if search:
        ctx.act(hwnd, search, 'edit', 'set_value', 'ok-use', label='type into the search box',
                check=ctx.expect_value(hwnd, search, 'edit', 'ok-use'))
        ctx.act(hwnd, search, 'edit', 'set_value', '', label='clear the search box',
                check=ctx.expect_value(hwnd, search, 'edit', ''))
    else:
        ctx.steps.append(('search box', 'FAIL', 'no search box found'))
    contacts = _first(ctx, hwnd, ('Contacts', '通讯录'), 'button')
    chats = _first(ctx, hwnd, ('Weixin', '微信', 'Chats', '聊天'), 'button')
    if contacts and chats:
        ctx.act(hwnd, contacts, 'button', 'invoke', label='open the Contacts tab')
        ctx.act(hwnd, chats, 'button', 'invoke', label='back to the Chats tab',
                check=lambda: _has_list(ctx, hwnd, ('Chats', '会话', '聊天')))
    else:
        ctx.steps.append(('navigation tabs', 'FAIL', f'nav buttons not found ({contacts}, {chats})'))
    ctx.step('screenshot in background', lambda: _shot(ctx, hwnd, 'wechat.png') and 'ok')


def _has_list(ctx, hwnd, names):
    lines = ctx.elements(hwnd, role='list')
    if not any(f'"{n}"' in line for n in names for line in lines):
        raise StepFailed(f'the chat list is not back ({len(lines)} lists)')


def _shot(ctx, hwnd, name, max_size=None):
    from PIL import Image
    out = SHOTS / name
    info = ctx.call('screenshot', window=hwnd, path=str(out), **({'max_size': max_size} if max_size else {}))
    img = Image.open(out).convert('RGB')
    lo, hi = img.convert('L').getextrema()
    if hi - lo < 10:
        raise StepFailed(f'screenshot is blank ({info.get("method")})')
    return img, info


def _diff(a, b, box):
    from PIL import ImageChops
    d = ImageChops.difference(a.crop(box), b.crop(box)).convert('L')
    hist = d.histogram()
    changed = sum(hist[24:])
    return changed / max(1, sum(hist))


def qq(ctx):
    """QQ (NT, Electron) exposes no accessibility tree: ok-use falls back to screenshots and posted clicks."""
    hwnd = _main_window('qq.exe', ('QQ',), ('Chrome_WidgetWin_1',))
    if not hwnd:
        raise Unsupported('QQ is not running with its main window open (not minimized)')
    ctx.target = Target([hwnd], [w.window_pid(hwnd)[0]])
    ctx.sentinel.take_foreground()
    ctx.step('inspect_window', lambda: ctx.call('inspect_window', window=hwnd)['kind'])
    state = {}

    def base():
        state['img'], state['info'] = _shot(ctx, hwnd, 'qq0.png', max_size=4000)
        return f"{state['img'].size} via {state['info'].get('method')}"
    if ctx.step('screenshot in background', base) != 'PASS':
        return
    width, height = state['img'].size
    # The left navigation bar: the chat-list icon is the first one, the contacts icon the second.
    # Positions in pixels at 100% scale, measured on QQ NT 9.x; they scale with the window's DPI and with the
    # screenshot (taken at full size here, so the screenshot frame is the window's own pixels).
    k = (w.user32.GetDpiForWindow(hwnd) or 96) / 96 * width / max(1, state['info'].get('real_size', [width])[0])
    chats_xy = (round(28 * k), round(63 * k))
    contacts_xy = (round(28 * k), round(103 * k))
    list_box = (round(width * .03), round(height * .08), round(width * .28), round(height * .9))

    def click(xy):
        ctx.call('click', x=xy[0], y=xy[1], window=hwnd, mode='background')
        time.sleep(.8)
        img, _ = _shot(ctx, hwnd, 'qq1.png', max_size=4000)
        return img

    def to_contacts():
        img = click(contacts_xy)
        change = _diff(state['img'], img, list_box)
        if change < .05:
            state['ignored'] = True
            raise Unsupported(f'QQ ignored the posted click ({change:.1%} of the list changed): Chromium '
                              'content often ignores background input')
        return f'{change:.0%} of the list changed'

    def back():
        if state.get('ignored'):
            raise Unsupported('skipped: the first background click was ignored')
        img = click(chats_xy)
        change = _diff(state['img'], img, list_box)
        if change > .25:
            raise StepFailed(f'the chat list did not come back ({change:.1%} still differs)')
        return f'{change:.0%} differs from before'

    ctx.step('background click: Contacts tab', to_contacts, allow_unsupported=True)
    ctx.step('background click: back to the chat list', back, allow_unsupported=True)


SCENARIOS = {'wechat': wechat, 'qq': qq}
