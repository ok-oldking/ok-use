"""Browser scenarios for background_matrix.py: Chrome and Edge with throwaway profiles, a local fixture page
and common public sites. Forms on public sites are filled in, never submitted."""
import atexit
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from ok_use import win32 as w
from foreground import StepFailed, Target, Unsupported

EXES = {'chrome': r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        'edge': r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'}

FIXTURE = '''<!doctype html><meta charset="utf-8"><title>ok-use BG fixture {tag}</title>
<label>Name<input id="person" aria-label="Name"></label>
<label>Notes<textarea id="notes" aria-label="Notes"></textarea></label>
<input aria-label="Read only" readonly value="unchanged">
<select id="country" aria-label="Country"><option>Japan</option><option>Norway</option><option>Norway extended</option></select>
<div role="tablist"><button role="tab" aria-selected="true">First</button>
<button role="tab" id="second" aria-selected="false" onclick="this.setAttribute('aria-selected','true')">Second</button></div>
<label><input type="checkbox" id="check">Enabled</label>
<fieldset><legend>Size</legend><label><input type="radio" name="size" value="s">Small</label>
<label><input type="radio" name="size" id="large" value="l">Large</label></fieldset>
<details id="more"><summary>More options</summary><p>Hidden text</p></details>
<a href="#done" id="link">Jump link</a>
<button onclick="window.submissions++">Submit test</button>
<script>window.submissions=0;</script>
'''


class Browser:
    """One throwaway-profile browser process; pages open in their own background windows."""
    _open = {}
    _pw = None

    @classmethod
    def get(cls, name):
        if name not in cls._open:
            cls._open[name] = cls(name)
        return cls._open[name]

    def __init__(self, name):
        from playwright.sync_api import sync_playwright
        exe = EXES[name]
        if not Path(exe).exists():
            raise Unsupported(f'{name} is not installed')
        self.name = name
        self.root = Path(tempfile.mkdtemp(prefix=f'ok-use-{name}-'))
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 4  # SW_SHOWNOACTIVATE
        self.proc = subprocess.Popen(
            [exe, '--user-data-dir=' + str(self.root / 'profile'), '--remote-debugging-port=0',
             '--no-startup-window', '--no-first-run', '--no-default-browser-check', '--disable-extensions',
             # msImplicitSignin: Edge would sign the throwaway profile into the Windows account, sync the
             # user's data into it and show a "Sync your profile" popup over the window.
             '--force-renderer-accessibility', '--disable-features=msEdgeSidebarV2,EdgeCollections,msImplicitSignin'],
            startupinfo=si, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        portfile = self.root / 'profile' / 'DevToolsActivePort'
        for _ in range(150):
            if portfile.exists() and portfile.read_text().strip():
                break
            time.sleep(.1)
        port = portfile.read_text().splitlines()[0]
        if Browser._pw is None:  # one sync Playwright per thread, shared by the browsers
            Browser._pw = sync_playwright().start()
        self.browser = Browser._pw.chromium.connect_over_cdp('http://127.0.0.1:' + port)
        self.session = self.browser.new_browser_cdp_session()
        atexit.register(self.close)

    def _procs(self):
        """Every process of this browser: Edge's launcher exits and hands over to a new browser process, so
        they are found by their profile folder, not as children of the process started here."""
        import psutil
        out = []
        for p in psutil.process_iter(['cmdline']):
            try:
                if any(str(self.root) in a for a in p.info['cmdline'] or ()):
                    out.append(p)
            except psutil.Error:
                pass
        return out

    def pids(self):
        return {self.proc.pid} | {p.pid for p in self._procs()}

    def open(self, url, title_hint=None, timeout=30):
        """Open url in a new background window; return (page, hwnd)."""
        ctx = self.browser.contexts[0]
        with ctx.expect_page(timeout=timeout * 1000) as created:
            self.session.send('Target.createTarget', {'url': url, 'newWindow': True, 'background': True})
        page = created.value
        try:
            page.wait_for_load_state('domcontentloaded', timeout=timeout * 1000)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.0)
        title = title_hint or page.title()
        pids = self.pids()
        deadline = time.time() + 10
        while time.time() < deadline:
            for h in w.enum_windows():
                if w.window_pid(h)[0] in pids and w.class_name(h) == 'Chrome_WidgetWin_1' and \
                        title[:25] in w.window_text(h) and w.user32.IsWindowVisible(h):
                    return page, h
            time.sleep(.2)
        raise StepFailed(f'no browser window titled {title[:40]!r}')

    def close(self):
        try:
            self.browser.close()
        except Exception:  # noqa: BLE001
            pass
        import psutil
        for p in self._procs():
            try:
                p.kill()
            except psutil.Error:
                pass
        self.proc.kill()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            pass
        time.sleep(.5)  # child processes release their profile files
        shutil.rmtree(self.root, ignore_errors=True)


def _prepare(ctx, browser, url, title_hint=None):
    b = Browser.get(browser)
    page, hwnd = b.open(url, title_hint)
    ctx.target = Target([hwnd], b.pids())
    _settle(ctx)
    return page, hwnd


def _settle(ctx, quiet=2.0, timeout=15.0):
    """A new browser window can take the foreground by itself a moment after it opens (Edge shows an owned
    popup): wait until the sentinel has stayed in front for `quiet` seconds before any step runs."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        ctx.sentinel.take_foreground()
        t0 = time.perf_counter()
        time.sleep(quiet)
        if not any(ctx.target.owns(h) for h in ctx.observer.foregrounds_since(t0)):
            return
    raise StepFailed('the new browser window kept taking the foreground by itself')


def _page_check(page, js, expected, what):
    def check():
        got = None
        for _ in range(10):
            got = page.evaluate(js)
            if got == expected:
                return
            time.sleep(.1)
        raise StepFailed(f'{what}: page has {got!r}, expected {expected!r}')
    return check


def fixture(browser, minimized=False):
    def run(ctx):
        tag = f'{browser}{"-min" if minimized else ""}'
        path = Path(tempfile.mkdtemp(prefix='ok-use-fixture-')) / 'fixture.html'
        path.write_text(FIXTURE.format(tag=tag), encoding='utf-8')
        page, hwnd = _prepare(ctx, browser, path.as_uri(), f'ok-use BG fixture {tag}')
        if minimized:
            w.user32.ShowWindow(hwnd, 7)  # SW_SHOWMINNOACTIVE
            time.sleep(.5)
            ctx.sentinel.take_foreground()
        a = dict(allow_unsupported=minimized)
        ctx.act(hwnd, 'Name', 'edit', 'set_value', 'Ada 王', **a,
                check=_page_check(page, 'person.value', 'Ada 王', 'Name'))
        ctx.act(hwnd, 'Notes', 'edit', 'set_value', 'First line\nSecond line', **a,
                check=_page_check(page, 'notes.value', 'First line\nSecond line', 'Notes'))
        ctx.act(hwnd, 'Country', 'combobox', 'select', 'Norway', **a,
                check=_page_check(page, 'country.value', 'Norway', 'Country'))
        ctx.act(hwnd, 'Country', 'combobox', 'select', 'Norway extended', **a,
                check=_page_check(page, 'country.value', 'Norway extended', 'Country'),
                label='select combobox Country = prefix-sharing option')
        ctx.act(hwnd, 'Country', 'combobox', 'select', 'Japan', **a,
                check=_page_check(page, 'country.value', 'Japan', 'Country'))
        ctx.act(hwnd, 'Second', 'tabitem', 'select', **a,
                check=_page_check(page, "second.getAttribute('aria-selected')", 'true', 'tab'))
        ctx.act(hwnd, 'Enabled', 'checkbox', 'toggle', **a, check=_page_check(page, 'check.checked', True, 'check'))
        ctx.act(hwnd, 'Large', 'radiobutton', 'select', allow_unsupported=True,
                check=_page_check(page, 'large.checked', True, 'radio'))
        ctx.act(hwnd, 'More options', 'button', 'expand', allow_unsupported=True,
                check=_page_check(page, 'more.open', True, 'details'))
        ctx.act(hwnd, 'Jump link', 'link', 'invoke', **a,
                check=_page_check(page, 'location.hash', '#done', 'link'))
        ctx.act(hwnd, 'Submit test', 'button', 'invoke', **a,
                check=_page_check(page, 'submissions', 1, 'button'))
        ctx.step('read-only field is refused', lambda: _expect_refusal(ctx, hwnd, 'Read only', 'edit'))
        ctx.step('page text in background', lambda: _has_text(ctx, hwnd, 'Submit test'))
        if minimized:
            ctx.step('screenshot of a minimized window is refused',
                     lambda: _expect_error(lambda: _screenshot(ctx, hwnd), 'minimized'))
        else:
            ctx.step('screenshot in background', lambda: _screenshot(ctx, hwnd))
    return run


def _expect_error(fn, needle):
    from ok_use.client import ToolError
    try:
        fn()
    except ToolError as e:
        if needle in str(e):
            return str(e)[:60]
        raise
    raise StepFailed(f'expected an error mentioning {needle!r}')


def _expect_refusal(ctx, hwnd, name, role):
    from ok_use.client import ToolError
    eid = ctx.element(hwnd, name, role)
    try:
        ctx.call('element_action', element=eid, action='set_value', value='must fail')
    except ToolError as e:
        return str(e)[:60]
    raise StepFailed('read-only field reported success')


def _has_text(ctx, hwnd, needle):
    text = ctx.call('element_text', window=hwnd, max_chars=20000)['text']
    if not text.strip() or needle not in text:
        raise StepFailed(f'{needle!r} not in page text ({len(text)} chars)')
    return f'{len(text)} chars'


def _screenshot(ctx, hwnd):
    out = Path(tempfile.mkdtemp(prefix='ok-use-shot-')) / 'shot.png'
    info = ctx.call('screenshot', window=hwnd, max_size=400, path=str(out))
    from PIL import Image
    img = Image.open(out).convert('L')
    lo, hi = img.getextrema()
    if hi - lo < 10:
        raise StepFailed(f'screenshot is blank ({info.get("method")})')
    return info.get('method', '')


def _search_site(url, js_value, names, title_hint=None, submit_never=True):
    """A public site's search box: set_value, verify through the DOM, then clear it. Never submitted."""
    def factory(browser):
        def run(ctx):
            page, hwnd = _prepare(ctx, browser, url, title_hint)
            # Mark the site's own search box so it can be found whatever its (sometimes rotating) label is.
            page.evaluate(f'(() => {{ const e = {js_value.removesuffix(".value")}; '
                          "if (e) e.setAttribute('aria-label', 'ok-use search box'); })()")
            time.sleep(.5)
            ctx.act(hwnd, 'ok-use search box', None, 'set_value', 'ok-use background test', index=0,
                    label='set_value the search box',
                    check=_page_check(page, js_value, 'ok-use background test', 'search box'))
            ctx.act(hwnd, 'ok-use search box', None, 'set_value', '', index=0, label='clear the search box',
                    check=_page_check(page, js_value, '', 'search box'))
            ctx.step('page text in background', lambda: _has_text(ctx, hwnd, ''))
        return run
    return factory


def httpbin_form(browser):
    def run(ctx):
        page, hwnd = _prepare(ctx, browser, 'https://httpbin.org/forms/post')
        ctx.act(hwnd, 'Customer name:', 'edit', 'set_value', 'Ada Lovelace', exact=False, index=0,
                check=_page_check(page, "document.querySelector('[name=custname]').value", 'Ada Lovelace', 'name'))
        ctx.act(hwnd, 'Medium', 'radiobutton', 'select', allow_unsupported=True,
                check=_page_check(page, "document.querySelector('[value=medium]').checked", True, 'radio'))
        ctx.act(hwnd, 'Bacon', 'checkbox', 'toggle',
                check=_page_check(page, "document.querySelector('[value=bacon]').checked", True, 'checkbox'))
        ctx.act(hwnd, 'Delivery instructions:', 'edit', 'set_value', 'Ring twice\nThen wait', exact=False, index=0,
                check=_page_check(page, "document.querySelector('[name=comments]').value", 'Ring twice\nThen wait',
                                  'textarea'))
        ctx.step('form was not submitted', lambda: _not_submitted(page))
    return run


def _not_submitted(page):
    if 'forms/post' not in page.url:
        raise StepFailed(f'page navigated to {page.url}')


def wikipedia_language(browser):
    def run(ctx):
        page, hwnd = _prepare(ctx, browser, 'https://www.wikipedia.org/')
        lines = ctx.elements(hwnd, role='combobox')
        if not lines:
            raise StepFailed('no language combo box')
        name = lines[0].split('"')[1] if '"' in lines[0] else None
        if not name:
            raise StepFailed(f'language combo box has no name: {lines[0][:60]}')
        ctx.act(hwnd, name, 'combobox', 'select', 'Deutsch', allow_unsupported=True,
                check=_page_check(page, 'document.getElementById("searchLanguage").value', 'de', 'language'))
    return run


def user_browser_readonly(ctx):
    """The user's own Edge/Chrome: read only, nothing is clicked or typed; prints no page content."""
    wins = [h for h in w.enum_windows() if w.class_name(h) == 'Chrome_WidgetWin_1' and w.user32.IsWindowVisible(h)
            and any(s in w.window_text(h) for s in (' - Microsoft\u200b Edge', ' - Microsoft Edge', ' - Google Chrome'))
            and not any(s in w.window_text(h) for s in ('ok-use BG fixture',))]
    own = set()
    for b in Browser._open.values():
        own |= b.pids()
    wins = [h for h in wins if w.window_pid(h)[0] not in own]
    if not wins:
        raise Unsupported('the user has no browser window open')
    hwnd = wins[0]
    ctx.target = Target([hwnd], [w.window_pid(hwnd)[0]])
    ctx.sentinel.take_foreground()
    ctx.step('find tabs', lambda: f"{len(ctx.elements(hwnd, role='tabitem'))} tabs")
    ctx.step('page text', lambda: _has_text(ctx, hwnd, ''))
    ctx.step('screenshot', lambda: _screenshot(ctx, hwnd))


def scenarios(args):
    out = {}
    for b in [x.strip() for x in args.browsers.split(',') if x.strip()]:
        out[f'{b}-fixture'] = fixture(b)
        out[f'{b}-fixture-minimized'] = fixture(b, minimized=True)
        out[f'{b}-wikipedia-search'] = _search_site(
            'https://www.wikipedia.org/', 'document.getElementById("searchInput").value',
            ['Search Wikipedia', 'Search'])(b)
        out[f'{b}-wikipedia-language'] = wikipedia_language(b)
        out[f'{b}-bing-search'] = _search_site(
            'https://www.bing.com/?cc=us', 'document.getElementById("sb_form_q").value',
            ['Enter your search term', 'Search', '0 characters out of 2000'])(b)
        out[f'{b}-baidu-search'] = _search_site(
            'https://www.baidu.com/',
            '(document.querySelector("#chat-textarea") || document.getElementById("kw")).value', [],
            title_hint='百度')(b)
        out[f'{b}-httpbin-form'] = httpbin_form(b)
    out['user-browser-readonly'] = user_browser_readonly
    return out
